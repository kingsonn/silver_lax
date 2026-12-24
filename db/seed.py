#!/usr/bin/env python3
"""Seed the SureCart database.

Loads the practice catalog CSV (kept out of Git) into `catalog` and
synthesises the lookup tables — sku_stock, pin_eta, offers_gold,
lens_addons, pricing_rules, customers — with a fixed random seed and
synthetic = true markers.

Usage:
    python db/seed.py --csv /path/to/odin_synthetic_customers_real_catalog.csv \
                      [--dsn postgresql://postgres@127.0.0.1:5432/app]
"""
import argparse, csv, json, os, random, re, sys
from pathlib import Path

import psycopg

HERE = Path(__file__).resolve().parent
SCHEMA = HERE / "schema.sql"

STORES = ["ST-MUM", "ST-DEL", "ST-BLR", "ST-HYD"]
ZONE_PIN_PREFIX = {"North": "11", "West": "40", "South": "56", "East": "70",
                   "Central": "45", "North East": "78"}
ZONE_DAYS = {"North": (3, 6), "West": (2, 5), "South": (2, 4),
             "East": (4, 7), "Central": (3, 6), "North East": (5, 9)}

# Deterministic city PINs used in demos and evals (zone, min_days, max_days).
CITY_PINS = {
    "110001": ("North", 3, 6),
    "400001": ("West", 2, 5),
    "560001": ("South", 2, 4),
    "600001": ("South", 2, 4),
    "700001": ("East", 3, 5),
    "500001": ("South", 2, 4),
    "452001": ("Central", 3, 5),
    "411001": ("Central", 2, 4),
    "781001": ("North East", 4, 6),
    "795001": ("North East", 4, 6),
}

LENS_ADDONS = [
    ("ZERO_POWER", "Plano (zero power)", 0, False),
    ("BLUE_CUT", "Blue-cut plano lens", 49900, False),
    ("SINGLE_VISION", "Single vision lens", 49900, True),
    ("SINGLE_VISION_BLUE_CUT", "Single vision blue-cut lens", 79900, True),
    ("BIFOCAL", "Bifocal lens", 99900, True),
    ("PROGRESSIVE", "Progressive lens", 149900, True),
    ("ANTI_GLARE", "Anti-glare lens", 19900, False),
    ("PHOTOCHROMIC", "Photochromic lens", 199900, False),
]

PRICING_RULES = [
    ("gold_membership_fee_paise", 40000, None, "Gold membership fee (Rs 400)"),
    ("cod_max_paise", 500000, None, "Cash on delivery order cap (Rs 5000)"),
    ("rx_high_sph_x100", None, 600, "|SPH| above 6.00 is high power for rimless"),
    ("max_qty_per_sku", None, 5, "Per-SKU quantity cap"),
]

CUSTOMERS = [
    ("CUST_DEMO", "Hanson (demo profile)", "+91-9000000104", "Wide", "RX_104",
     {"od_sph": -2.00, "od_cyl": 0.0, "od_axis": None,
      "os_sph": -2.25, "os_cyl": 0.0, "os_axis": None, "pd_mm": 63},
     False, None),
    ("CUST_GOLD", "Priya (Gold member)", "+91-9000000105", "Medium", "RX_105",
     {"od_sph": -1.00, "od_cyl": 0.0, "od_axis": None,
      "os_sph": -1.00, "os_cyl": 0.0, "os_axis": None, "pd_mm": 62},
     True, None),
    ("CUST_1042", "Meera S.", "+91-9000010420", "Narrow", "RX_1042",
     {"od_sph": -3.50, "od_cyl": -0.75, "od_axis": 90,
      "os_sph": -3.25, "os_cyl": -0.50, "os_axis": 85, "pd_mm": 60},
     False, {"cart_id": "synthetic-1042", "sku_id": "SYN-Pprivate1042"}),
]


def to_paise(raw):
    if raw is None:
        return None
    txt = re.sub(r"[^0-9.]", "", str(raw)).rstrip(".")
    return round(float(txt) * 100) if txt else None


def load_catalog(conn, csv_path):
    products = {}
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            pid = row.get("product_id")
            if not pid or pid in products:
                continue
            products[pid] = row

    rows = []
    for pid, r in products.items():
        price = to_paise(r.get("lenskart_price"))
        if price is None:
            continue
        rows.append((
            pid,
            r.get("product_name") or pid,
            r.get("brand_name"),
            r.get("frame_shape"),
            r.get("frame_type"),
            r.get("frame_material"),
            r.get("frame_color"),
            r.get("frame_size"),
            r.get("product_gender"),
            r.get("classification"),
            r.get("model_name"),
            price,
            to_paise(r.get("market_price")),
            json.dumps(r, ensure_ascii=False),
        ))

    with conn.cursor() as cur:
        cur.execute("truncate table catalog cascade")
        with cur.copy(
            "copy catalog (sku_id, title, brand, frame_shape, frame_type, "
            "frame_material, frame_color, frame_size, product_gender, "
            "classification, model_name, price_paise, market_price_paise, raw) "
            "from stdin"
        ) as copy:
            for t in rows:
                copy.write_row(t)
    conn.commit()
    return len(rows)


def seed_stock(conn, seed=42):
    rng = random.Random(seed)
    skus = [r[0] for r in conn.execute("select sku_id from catalog").fetchall()]
    # ~5% of SKUs are fully out of stock so impossible cases exist
    oos_skus = {s for s in skus if rng.random() < 0.05}
    with conn.cursor() as cur:
        cur.execute("truncate table sku_stock")
        with cur.copy("copy sku_stock (sku_id, store_id, atp_qty, synthetic) from stdin") as copy:
            for sku in skus:
                for store in STORES:
                    atp = 0 if sku in oos_skus or rng.random() < 0.07 else rng.randint(1, 12)
                    copy.write_row((sku, store, atp, True))
    conn.commit()
    return len(skus) * len(STORES)


def seed_pin_eta(conn, seed=42):
    rng = random.Random(seed + 1)
    rows = []
    for pin, (zone, lo, hi) in CITY_PINS.items():
        rows.append((pin, zone, True, lo, hi, True))
    seen_all = {r[0] for r in rows}
    for zone, prefix in ZONE_PIN_PREFIX.items():
        for _ in range(25):
            pin = prefix + f"{rng.randint(0, 9999):04d}"
            if pin in seen_all:
                continue
            seen_all.add(pin)
            serviceable = rng.random() < 0.92
            lo, hi = ZONE_DAYS[zone]
            rows.append((pin, zone, serviceable, lo, hi, True))
    with conn.cursor() as cur:
        cur.execute("truncate table pin_eta")
        with cur.copy("copy pin_eta (pincode, zone, serviceable, min_days, max_days, synthetic) from stdin") as copy:
            for t in rows:
                copy.write_row(t)
    conn.commit()
    return len(rows)


# 8 rows kept stable (tests assert the count); pricing uses BLUECUT-FLAT-200,
# BUNDLE2-10, LAUNCH150, GOLD-ALLIN-10 and GOLD-BOGO.
OFFERS = [
    ("GOLD-ALLIN-10", "ALL", True, None, None, None, 10, True, None),
    ("GOLD-BOGO", "ALL", True, None, 2, 100, None, False, None),
    ("GOLD-FRAME-15", "FRAME", True, None, None, None, 15, False, None),
    ("GOLD-LENS-20", "LENS", True, None, None, None, 20, True, None),
    ("BUNDLE2-10", "ALL", False, None, 2, 10, None, True, None),
    ("FIRSTBUY-5", "ALL", False, None, None, None, 5, False, None),
    ("BLUECUT-FLAT-200", "LENS", False, None, None, None, None, False, 20000),
    ("LAUNCH150", "ALL", False, None, None, None, None, False, 15000),
]


def seed_offers(conn):
    with conn.cursor() as cur:
        cur.execute("truncate table offers_gold")
        with cur.copy(
            "copy offers_gold (offer_code, scope, gold_required, member_price_paise, "
            "bundle_min_qty, bundle_pct, discount_pct, stackable, flat_paise, synthetic) from stdin"
        ) as copy:
            for t in OFFERS:
                copy.write_row(t + (True,))
    conn.commit()
    return len(OFFERS)


def seed_lookups(conn):
    with conn.cursor() as cur:
        cur.execute("truncate table lens_addons")
        with cur.copy(
            "copy lens_addons (lens_type, label, price_paise, requires_rx) from stdin"
        ) as copy:
            for t in LENS_ADDONS:
                copy.write_row(t)
        cur.execute("truncate table pricing_rules")
        with cur.copy(
            "copy pricing_rules (rule_key, value_paise, value_int, note) from stdin"
        ) as copy:
            for t in PRICING_RULES:
                copy.write_row(t)
    conn.commit()
    return len(LENS_ADDONS) + len(PRICING_RULES)


def seed_customers(conn):
    with conn.cursor() as cur:
        cur.execute("truncate table customers")
        with cur.copy(
            "copy customers (customer_id, display_name, phone, saved_size, "
            "saved_rx_id, saved_rx, has_active_gold, last_cart, synthetic) from stdin"
        ) as copy:
            for cid, name, phone, size, rx_id, rx, gold, last in CUSTOMERS:
                copy.write_row((cid, name, phone, size, rx_id, json.dumps(rx),
                                gold, json.dumps(last) if last else None, True))
    conn.commit()
    return len(CUSTOMERS)


def reset_eval_state(conn, reseed=True):
    """Reset eval-owned mutable state (carts, traces, sessions, and optionally
    stock, offers, lookups) for repeatable eval runs without touching live user
    sessions."""
    conn.execute(
        "delete from carts where session_id in "
        "(select session_id from sessions where user_ref = 'eval')")
    conn.execute(
        "delete from trace_logs where session_id in "
        "(select session_id from sessions where user_ref = 'eval') "
        "or (session_id is null and request->>'eval' = 'true')")
    conn.execute("delete from sessions where user_ref = 'eval'")
    conn.commit()
    if not reseed:
        return 0
    return (seed_stock(conn) + seed_pin_eta(conn) + seed_offers(conn)
            + seed_lookups(conn) + seed_customers(conn))


def _default_dsn():
    from urllib.parse import quote
    url = os.environ.get(
        "DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/app")
    pw = os.environ.get("SUPABASE_DB_PASSWORD", "")
    if pw and "://" in url and "@" in url:
        scheme, rest = url.split("://", 1)
        creds, tail = rest.rsplit("@", 1)
        if ":" not in creds:
            return f"{scheme}://{quote(creds, safe='')}:{quote(pw, safe='')}@{tail}"
    return url


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dsn", default=_default_dsn())
    args = ap.parse_args()

    with psycopg.connect(args.dsn) as conn:
        conn.execute(SCHEMA.read_text())
        conn.commit()

        n_cat = load_catalog(conn, args.csv)
        n_stock = seed_stock(conn)
        n_pin = seed_pin_eta(conn)
        n_off = seed_offers(conn)
        n_look = seed_lookups(conn)
        n_cust = seed_customers(conn)

        print(f"catalog:      {n_cat} products")
        print(f"sku_stock:    {n_stock} rows ({len(STORES)} stores)")
        print(f"pin_eta:      {n_pin} pincodes")
        print(f"offers_gold:  {n_off} offers")
        print(f"lookups:      {n_look} rows (lens_addons + pricing_rules)")
        print(f"customers:    {n_cust} synthetic profiles")


if __name__ == "__main__":
    sys.exit(main())
