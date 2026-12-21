"""Upload a try-on catalog JSON file's frame records into Supabase frame_profiles.record.

Usage:
  python db/sync_catalog_json.py [catalog.json]
"""
import json
import os
import sys
from pathlib import Path
from urllib.parse import quote

import psycopg
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG = ROOT / "frontend" / "public" / "frames" / "catalog.json"


def load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def database_url() -> str:
    url = os.environ.get("DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/app")
    pw = os.environ.get("SUPABASE_DB_PASSWORD", "")
    if pw and "://" in url and "@" in url:
        scheme, rest = url.split("://", 1)
        creds, tail = rest.rsplit("@", 1)
        if ":" not in creds:
            return f"{scheme}://{quote(creds, safe='')}:{quote(pw, safe='')}@{tail}"
    return url


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_CATALOG
    data = json.loads(path.read_text(encoding="utf-8"))
    frames = data if isinstance(data, list) else data.get("frames", [])
    if not frames:
        print("no frames found")
        return 1
    load_env_file(ROOT / ".env")
    with psycopg.connect(database_url(), connect_timeout=20, prepare_threshold=None) as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "update frame_profiles set record = %s, image = %s, updated_at = now() "
                "where sku_id = %s",
                [(Jsonb(frame), frame.get("image"), frame["id"]) for frame in frames],
            )
            updated = cur.rowcount
    print(f"updated {updated}/{len(frames)} frame_profiles records from {path}")
    return 0 if updated == len(frames) else 1


if __name__ == "__main__":
    raise SystemExit(main())
