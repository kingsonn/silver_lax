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
            check=None,
            kwargs={"prepare_threshold": None, "autocommit": True,
                    "connect_timeout": int(POOL_TIMEOUT_S)})
    return _pool


def _run(fn):
    """Run fn(conn) on a pooled connection, retrying once on a dead connection.

    A per-checkout health query doubles every helper's round trips; instead a
    connection broken by a DB restart surfaces as OperationalError here and is
    replaced by one fresh attempt.
    """
    for attempt in (0, 1):
        try:
            with pool().connection() as c:
                return fn(c)
        except psycopg.OperationalError:
            if attempt:
                raise


def query(sql, params=None):
    def run(c):
        cur = c.execute(sql, params)
        rows = cur.fetchall()
        cols = [d.name for d in cur.description] if cur.description else []
        return [dict(zip(cols, r)) for r in rows]
    return _run(run)


def one(sql, params=None):
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql, params=None):
    return _run(lambda c: c.execute(sql, params).rowcount)


def execute_many(sql, rows):
    """Single round trip batch write (used for buffered trace logs)."""
    if not rows:
        return 0

    def run(c):
        with c.cursor() as cur:
            cur.executemany(sql, rows)
        return len(rows)
    return _run(run)


def call(fn_name, params):
    """Call a Postgres function with positional params, return its jsonb value."""
    sql = psycopg.sql.SQL("select {}({}) as result").format(
        psycopg.sql.Identifier(fn_name),
        psycopg.sql.SQL(",").join(psycopg.sql.Placeholder() * len(params)))
    return _run(lambda c: c.execute(sql, params).fetchone()[0])


def pipeline(ops):
    """Run several statements in one network round trip (psycopg pipeline).

    ops: list of (sql, params, many) tuples. Returns one result per op:
    list[dict] for statements with a result set, rowcount otherwise.
    """
    if not ops:
        return []

    def run(c):
        out = []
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
    return _run(run)


def js(value):
    return json.dumps(value, default=str)
