import json
import os

import psycopg
import psycopg_pool

import app.config as cfg

_pool = None
POOL_TIMEOUT_S = float(os.environ.get("POOL_TIMEOUT_S", "5"))


def pool():
    global _pool
    if _pool is None:
        _pool = psycopg_pool.ConnectionPool(
            cfg.DATABASE_URL, min_size=1, max_size=8, open=True,
            timeout=POOL_TIMEOUT_S, max_lifetime=300.0, max_idle=120.0,
            check=psycopg_pool.ConnectionPool.check_connection,
            kwargs={"prepare_threshold": None, "autocommit": True,
                    "connect_timeout": int(POOL_TIMEOUT_S)})
    return _pool


def query(sql, params=None):
    with pool().connection() as c:
        cur = c.execute(sql, params)
        rows = cur.fetchall()
        cols = [d.name for d in cur.description] if cur.description else []
        return [dict(zip(cols, r)) for r in rows]


def one(sql, params=None):
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql, params=None):
    with pool().connection() as c:
        return c.execute(sql, params).rowcount


def execute_many(sql, rows):
    """Single round trip batch write (used for buffered trace logs)."""
    if not rows:
        return 0
    with pool().connection() as c:
        with c.cursor() as cur:
            cur.executemany(sql, rows)
        return len(rows)


def call(fn_name, params):
    """Call a Postgres function with positional params, return its jsonb value."""
    sql = psycopg.sql.SQL("select {}({}) as result").format(
        psycopg.sql.Identifier(fn_name),
        psycopg.sql.SQL(",").join(psycopg.sql.Placeholder() * len(params)))
    with pool().connection() as c:
        cur = c.execute(sql, params)
        return cur.fetchone()[0]


def pipeline(ops):
    """Run several statements in one network round trip (psycopg pipeline).

    ops: list of (sql, params, many) tuples. Returns one result per op:
    list[dict] for statements with a result set, rowcount otherwise.
    """
    if not ops:
        return []
    out = []
    with pool().connection() as c:
        cursors = []
        with c.pipeline():
            for sql, params, many in ops:
                if many:
                    cur = c.cursor()
                    cur.executemany(sql, params or [])
                else:
                    cur = c.execute(sql, params)
                cursors.append(cur)
        for cur in cursors:
            if cur.description:
                cols = [d.name for d in cur.description]
                out.append([dict(zip(cols, r)) for r in cur.fetchall()])
            else:
                out.append(cur.rowcount)
    return out


def js(value):
    return json.dumps(value, default=str)
