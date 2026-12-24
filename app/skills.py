"""The six deterministic skills. Every result cites SKU IDs and DB rows.

Skills are thin functions over Postgres (filter, price, stock/ETA, Rx,
commit); the independent guard (app/guard.py) and SQL commit function
re-verify before any write.
"""
import json
import math
import re
import time
from datetime import date, timedelta

import app.db as db
import app.guard as guard
import app.intent as intent

TRACE_INSERT = (
    "insert into trace_logs (session_id, step, tool, request, response, ms, "
    "tokens, cost_paise, guard_verdict, llm_calls, rate_limited) "
    "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
)

_CACHE = {"rules": (0.0, None), "pins": (0.0, {}), "catalog": (0.0, None),
          "customers": (0.0, None), "stock": {}}
STOCK_TTL_S = 15.0


class Trace:
    """Buffers trace rows for the request and flushes in one batch."""

    def __init__(self, session_id=None):
        self.session_id = session_id
        self.rows = []
        self.llm_calls = 0
        self.tokens = 0
        self.cost_paise = 0
        self.t0 = time.perf_counter()
        self.stages = []

    def add(self, step, tool, request=None, response=None, ms=0,
            guard_verdict=None, llm_calls=0, rate_limited=False):
        self.rows.append((
            self.session_id, str(step), tool,
            json.dumps(request or {}, default=str)[:4000],
            json.dumps(response or {}, default=str)[:4000],
            int(ms), int(self.tokens if tool == "intent_llm" else 0),
            int(self.cost_paise if tool == "intent_llm" else 0),
            guard_verdict, int(llm_calls), bool(rate_limited)))

    def stage(self, name, label):
        self.stages.append({"name": name, "label": label,
                            "at_ms": int((time.perf_counter() - self.t0) * 1000)})

    def flush(self):
        try:
            db.execute_many(TRACE_INSERT, self.rows)
        except Exception:
            pass  # tracing must never fail a shopping request
        self.rows = []


def load_rules():
    now = time.time()
    ts, val = _CACHE["rules"]
    if val is not None and now - ts < 300:
        return val
    rows = db.one(
        "select (select json_agg(l) from lens_addons l) as adds, "
        "(select json_agg(p) from pricing_rules p) as rules")
    adds = {r["lens_type"]: r for r in (rows["adds"] or [])}
    rules = {r["rule_key"]: r for r in (rows["rules"] or [])}
    out = {
        "lens_addons": adds,
        "rules": rules,
        "gold_fee_paise": (rules.get("gold_membership_fee_paise") or {}).get("value_paise") or 40000,
        "cod_max_paise": (rules.get("cod_max_paise") or {}).get("value_paise") or 500000,
        "rx_high_sph_x100": (rules.get("rx_high_sph_x100") or {}).get("value_int") or 600,
    }
    _CACHE["rules"] = (now, out)
    return out


def get_pin(pincode):
    if not pincode:
        return None
    now = time.time()
    ts, cache = _CACHE["pins"]
    if now - ts > 300:
        cache = {}
        _CACHE["pins"] = (now, cache)
    if pincode not in cache:
        try:
            row = db.one(
                "select pincode, zone, serviceable, min_days, max_days from pin_eta "
                "where pincode=%s", [pincode])
        except Exception:
            # Never cache a failed lookup: a transient DB blip must not turn a
            # valid saved PIN into "unserviceable" for the next 5 minutes.
            return None
        if row is not None:
            cache[pincode] = row
        return row
    return cache[pincode]


def serviceable_pins(limit=3, exclude=None):
    now = time.time()
    ts, cache = _CACHE["pins"]
    if now - ts > 300:
        cache = {}
        _CACHE["pins"] = (now, cache)
    key = "__serviceable__"
    if key not in cache:
        rows = db.query("select pincode from pin_eta where serviceable = true "
                        "order by pincode")
        cache[key] = [r["pincode"] for r in rows]
    return [p for p in cache[key] if p != exclude][:limit]


def load_customers() -> dict:
    now = time.time()
    ts, val = _CACHE["customers"]
    if val is None or now - ts > 300:
        rows = db.query("select * from customers")
        val = {r["customer_id"]: r for r in rows}
        _CACHE["customers"] = (now, val)
    return val


def lens_options() -> list:
    adds = load_rules()["lens_addons"]
    return [{"lens_type": k, "label": v.get("label") or k,
             "price_paise": v.get("price_paise") or 0,
             "requires_rx": bool(v.get("requires_rx"))}
            for k, v in adds.items()]


def active_offers(trace=None) -> dict:
    t0 = time.perf_counter()
    rules = load_rules()
    rows = db.query(
        "select offer_code, scope, gold_required, discount_pct, flat_paise, "
        "bundle_min_qty, bundle_pct from offers_gold order by gold_required, offer_code")
    scope_label = {"ALL": "all items", "FRAME": "frames", "LENS": "lenses"}
    offers = []
    for r in rows:
        if r.get("discount_pct"):
            benefit = f"{r['discount_pct']}% off"
        elif r.get("flat_paise"):
            benefit = f"flat \u20b9{r['flat_paise'] // 100} off"
        elif r.get("bundle_pct"):
            benefit = (f"{r['bundle_pct']}% off when you buy "
                       f"{r['bundle_min_qty'] or 2}+ items")
        else:
            benefit = "special offer"
        offers.append({
            "code": r["offer_code"],
            "scope": r["scope"],
            "title": f"{benefit} on {scope_label.get(r['scope'], r['scope'].lower())}",
            "gold_required": bool(r["gold_required"]),
            "stackable": bool(r.get("stackable")),
        })
    out = {
        "offers": offers,
        "gold_fee_paise": rules["gold_fee_paise"],
        "cod_max_paise": rules["cod_max_paise"],
        "rows": len(rows),
    }
    if trace is not None:
        ms = int((time.perf_counter() - t0) * 1000)
        trace.add(4, "active_offers", {}, {"count": len(offers)}, ms)
    return out


def load_catalog() -> list:
    now = time.time()
    ts, rows = _CACHE["catalog"]
    if rows is None or now - ts > 300:
        rows = db.query(
            "select sku_id, title, brand, frame_shape, frame_type, frame_material, "
            "frame_color, frame_size, product_gender, classification, price_paise, "
            "rating, coalesce(image_url, raw->>'image_url') as image_url "
            "from catalog")
        _CACHE["catalog"] = (now, rows)
    return rows


ZONE_STORES = {"North": "ST-DEL", "West": "ST-MUM", "South": "ST-BLR",
               "East": "ST-HYD", "Central": "ST-MUM", "North East": "ST-DEL"}


def invalidate_stock():
    _CACHE["stock"] = {}


def stock_snapshot(pincode: str | None = None) -> dict:
    """Per-SKU ATP. With a serviceable pincode, prefer the zone's store ATP
    and fall back to global ATP when that store has none. Cached briefly;
    invalidated on every committed order."""
    pin = get_pin(pincode) if pincode else None
    store = ZONE_STORES.get((pin or {}).get("zone")) if pin and pin.get("serviceable") else None
    key = store or "__all__"
    now = time.time()
    hit = _CACHE["stock"].get(key)
    if hit and now - hit[0] < STOCK_TTL_S:
        return hit[1]
    if store:
        rows = db.query(
            "select sku_id, "
            "coalesce(sum(case when store_id = %s then atp_qty else 0 end),0)::int as preferred, "
            "coalesce(sum(atp_qty),0)::int as atp from sku_stock "
            "group by sku_id", [store])
        snap = {r["sku_id"]: (r["preferred"] if r["preferred"] > 0 else r["atp"])
                for r in rows}
    else:
        rows = db.query(
            "select sku_id, coalesce(sum(atp_qty),0)::int as atp from sku_stock "
            "group by sku_id")
        snap = {r["sku_id"]: r["atp"] for r in rows}
    _CACHE["stock"][key] = (now, snap)
    return snap


# --------------------------------------------------------------------------
# Skill 1: intent_compiler + catalog-grounded LLM turn compiler
# --------------------------------------------------------------------------
_BUTTON_CLICKS = {
    "zero_power", "zero power", "confirm_order", "confirm order",
    "confirm. pay online.", "confirm. pay online", "confirm pay online",
    "pay_online", "pay online", "pay now", "cod", "cash on delivery",
    "pay cod", "confirm. cash on delivery.", "confirm cash on delivery",
    "without gold", "with gold", "no gold", "gold", "remove gold",
    "view basket", "show me my basket", "show my basket",
    "track my order", "show options", "keep exploring", "keep browsing",
    "order the one i'm wearing", "order the one i am wearing",
    "order the one im wearing",
}
_BARE_PIN_RE = re.compile(r"^\d{6}$")
_BARE_ORDINAL_RE = re.compile(r"^(?:[1-9]|10)$")
_BARE_SKU_RE = re.compile(r"^SYN-[A-Za-z0-9]+$")
_ROTATE_RE = re.compile(
    r"^(?:please\s+)?(?:show(?:\s+me)?\s+|give\s+me\s+|find\s+|i\s+want\s+)?"
    r"(?:something\s+(?:different|else|new)|another(?:\s+one)?|"
    r"other\s+(?:options?|frames?|ones?)|more\s+(?:options?|frames?|"
    r"like\s+(?:this|these))|next\s+(?:ones?|options?|frames?)|show\s+more)"
    r"(?:\s+please)?$", re.I)


def is_llm_fast_path(message: str, slots: dict) -> bool:
    """Strict 0-LLM fast path: bare PIN, exact chip/button clicks, exact SKU
    IDs, option ordinals, and short structured variable answers (budget, date,
    Rx, rim type) with no semantic content."""
    m = (message or "").strip()
    low = m.lower().strip(" .!?")
    if _BARE_PIN_RE.match(m) or _BARE_ORDINAL_RE.match(m) or _BARE_SKU_RE.match(m):
        return True
    if low in _BUTTON_CLICKS:
        return True
    if slots.get("dna_delta"):
        return True
    if _ROTATE_RE.match(low):
        return True
    structured_keys = ("pincode", "budget_inr", "budget_paise", "deadline_iso",
                       "rx", "zero_power", "affirmative", "selection_ordinal",
                       "lens_type", "payment_status", "basket_choice",
                       "gold_choice", "frame_type")
    if any(slots.get(k) not in (None, False, [], "") for k in structured_keys):
        words = re.findall(r"[a-zA-Z0-9₹]+", low)
        limit = 10 if slots.get("deadline_iso") else 6
        if len(words) <= limit and not intent.needs_llm(slots):
            return True
    return False


def skill_intent_compile(message, trace, *, session_cost_paise=0,
                         force_llm_fail=None, allow_llm=True, today=None,
                         session_id=None, context=None):
    t0 = time.perf_counter()
    trace.stage("intent", "Understanding your request")
    slots = intent.parse(message, today=today)
    llm_meta = None
    use_llm = (allow_llm and not is_llm_fast_path(message, slots)
               and intent.needs_llm(slots)) \
        or force_llm_fail is not None
    if use_llm and force_llm_fail is None:
        trace.stage("intent_llm", "Understanding your request")
        # fast_path stays 0-LLM; natural language always goes to the compiler
        pass
    if use_llm:
        import app.llm as llm
        ctx = dict(context or {})
        res = llm.compile_turn(
            message, context=ctx, session_cost_paise=session_cost_paise,
            session_id=session_id, force_fail_status=force_llm_fail)
        llm_meta = {k: res[k] for k in ("ok", "tokens", "cost_paise", "ms",
                                        "error", "breaker_open", "fast_mode",
                                        "attempted")}
        llm_meta["act"] = (res.get("plan") or {}).get("act")
        if res["attempted"]:
            trace.llm_calls += 1
        trace.tokens += res["tokens"]
        trace.cost_paise += res["cost_paise"]
        if res["ok"] and res.get("plan"):
            slots["llm_turn"] = res["plan"]
            llm_meta["ok"] = True
        if res.get("fast_mode"):
            slots["fast_mode"] = True
        trace.add(len(trace.rows) + 1, "intent_llm",
                  {"message": message[:300], "act": llm_meta.get("act")},
                  llm_meta, res["ms"],
                  llm_calls=1 if res["attempted"] else 0)
    ms = int((time.perf_counter() - t0) * 1000)
    trace.add(1, "intent_compiler", {"message": message[:300]},
              {"slots": slots, "llm": llm_meta, "ms": ms}, ms)
    return slots, llm_meta


# --------------------------------------------------------------------------
# Skill 2: filter_catalog
# --------------------------------------------------------------------------
COLOR_FAMILY_SQL = {
    "Black": ["%black%"],
    "Brown": ["%brown%", "demi"],
    "Blue": ["%blue%"],
    "Transparent": ["%transparent%", "%crystal%"],
    "Gunmetal": ["%gunmetal%"],
    "Gold": ["%gold%"],
    "Silver": ["silver"],
    "Grey": ["%grey%", "%gray%"],
    "Tortoise": ["tortoise"],
    "Red": ["%red%"], "Green": ["%green%"], "Pink": ["%pink%"],
    "White": ["white"], "Purple": ["%purple%", "%violet%"],
    "Orange": ["%orange%"], "Yellow": ["%yellow%"], "Copper": ["%copper%"],
}


def _like(value, pat):
    v = (value or "").lower()
    p = pat.lower()
    core = p.strip("%")
    if p.startswith("%") and p.endswith("%"):
        return core in v
    if p.startswith("%"):
        return v.endswith(core)
    if p.endswith("%"):
        return v.startswith(core)
    return v == p


def _color_match(color, fams):
    for fam in fams:
        for p in COLOR_FAMILY_SQL.get(fam, [f"%{fam.lower()}%"]):
            if _like(color, p):
                return True
    return False


def _material_match(mat, m):
    mat = (mat or "").lower()
    if m == "Titanium":
        return mat == "titanium"
    if m == "Acetate":
        return "acetate" in mat
    if m == "Metal":
        return mat in ("metal", "stainless steel", "wire")
    if m == "Stainless Steel":
        return mat == "stainless steel"
    if m == "Non-Metal":
        return mat == "non-metal"
    return mat == m.lower()


def _listify(value) -> list[str]:
    if value in (None, "", False):
        return []
    seq = value if isinstance(value, (list, tuple, set)) else [value]
    return [str(v).strip() for v in seq if str(v).strip()]


def filter_catalog(search: dict, trace: Trace, limit=80, stock=None) -> list:
    """Pure-Python filter over the cached catalog + a live stock snapshot.

    Catalog rows are static (cached in process); stock is passed in from the
    turn-start prefetch or fetched here, so every quote still checks live ATP.
    """
    t0 = time.perf_counter()
    trace.stage("catalog", "Searching frames in catalog")
    catalog = load_catalog()
    if stock is None:
        stock = stock_snapshot()
    sizes = [s.lower() for s in _listify(search.get("frame_size"))]
    shapes = {s.lower() for s in _listify(search.get("shapes"))}
    colors = _listify(search.get("colors"))
    genders = _listify(search.get("gender"))
    materials = _listify(search.get("material"))
    frame_types = [t.lower() for t in _listify(search.get("frame_type"))]
    brand = (search.get("brand") or "").lower()
    excl_sun = search.get("exclude_sunglasses", True)
    rows = []
    for c in catalog:
        if sizes and (c.get("frame_size") or "").lower() not in sizes:
            continue
        if shapes and (c.get("frame_shape") or "").lower() not in shapes:
            continue
        if colors and not _color_match(c.get("frame_color"), colors):
            continue
        if genders:
            pg = c.get("product_gender")
            ok = False
            for gender in genders:
                if gender in ("Men", "Women"):
                    ok = ok or pg in (gender, "Unisex")
                elif gender in ("Boys", "Girls"):
                    ok = ok or pg in (gender, "Unisex")
                else:
                    ok = ok or pg == gender
            if not ok:
                continue
        if materials and not any(_material_match(c.get("frame_material"), m) for m in materials):
            continue
        if frame_types and (c.get("frame_type") or "").lower() not in frame_types:
            continue
        if brand and (c.get("brand") or "").lower() != brand:
            continue
        if excl_sun and "sunglass" in (c.get("classification") or "").lower():
            continue
        atp = stock.get(c["sku_id"], 0)
        if atp <= 0:
            continue
        r = dict(c)
        r["atp_qty"] = atp
        rows.append(r)
    if search.get("lightweight"):
        def _key(c):
            mat = (c.get("frame_material") or "").lower()
            ft = (c.get("frame_type") or "").lower()
            light = 0 if (mat in ("tr90", "ultem", "polycarbonate")
                          or ft == "half rim") else 1
            return (light, c["price_paise"], c["sku_id"])
    else:
        def _key(c):
            return (c["price_paise"], c["sku_id"])
    rows.sort(key=_key)
    rows = rows[:int(limit)]
    ms = int((time.perf_counter() - t0) * 1000)
    trace.add(2, "filter_catalog", search,
              {"count": len(rows), "top": [r["sku_id"] for r in rows[:5]]}, ms)
    return rows


# --------------------------------------------------------------------------
# Skill 3: check_rx_compatibility
# --------------------------------------------------------------------------
def check_rx_compatibility(frame: dict, rx: dict | None, lens_type: str,
                           trace: Trace, label: str = "PRIMARY") -> dict:
    t0 = time.perf_counter()
    trace.stage("rx", "Checking prescription compatibility")
    rules = load_rules()
    res = guard.rx_compatibility(
        frame or {}, rx, lens_type,
        {"rx_high_sph_x100": rules["rx_high_sph_x100"]})
    res["wearer_id"] = label
    ms = int((time.perf_counter() - t0) * 1000)
    rx_dict = rx if isinstance(rx, dict) else {}
    trace.add(3, "check_rx_compatibility",
              {"sku_id": (frame or {}).get("sku_id"), "lens_type": lens_type,
               "wearer_id": label,
               "rx_keys": sorted(k for k, v in rx_dict.items() if v is not None)},
              res, ms)
    return res


# --------------------------------------------------------------------------
# Skill 4: calculate_true_price (SQL pricing engine)
# --------------------------------------------------------------------------
def price_candidates(candidates: list, lens_type: str, qty: int,
                     has_active_gold: bool, trace: Trace) -> dict:
    if not candidates:
        return {}
    t0 = time.perf_counter()
    trace.stage("pricing", "Pricing all-in with eligible offers")
    skus = [c["sku_id"] for c in candidates]
    out = db.call("price_candidates",
                  [skus, lens_type, int(qty), bool(has_active_gold), False])
    ms = int((time.perf_counter() - t0) * 1000)
    trace.add(4, "calculate_true_price",
              {"count": len(skus), "lens_type": lens_type, "qty": qty,
               "has_active_gold": bool(has_active_gold)},
              {"sample_total": next(iter(out.values()), {}).get("total_paise"),
               "offer_codes": sorted({o for v in out.values() for o in v.get("applied_offers", [])})},
              ms)
    return out


def price_basket(items: list, has_active_gold: bool, use_gold: bool,
                 trace: Trace) -> dict:
    t0 = time.perf_counter()
    trace.stage("pricing", "Pricing basket with Gold comparison")
    out = db.call("price_cart", [json.dumps(items), bool(has_active_gold), bool(use_gold)])
    ms = int((time.perf_counter() - t0) * 1000)
    trace.add(4, "calculate_true_price",
              {"items": [{"sku_id": i["sku_id"], "qty": i.get("qty", 1),
                          "lens_type": i.get("lens_type")} for i in items],
               "has_active_gold": bool(has_active_gold), "use_gold": bool(use_gold)},
              out, ms)
    return out


# --------------------------------------------------------------------------
# Skill 5: check_stock_and_eta
# --------------------------------------------------------------------------
def check_stock_and_eta(pincode: str, items: list, trace: Trace,
                        max_eta_days: int | None = None,
                        deadline_iso: str | None = None,
                        today: date | None = None) -> dict:
    t0 = time.perf_counter()
    trace.stage("stock", "Checking live stock and delivery ETA")
    today = today or date.today()
    pin = get_pin(pincode)
    stock_ok = all((it.get("atp_qty") if it.get("atp_qty") is not None else 1)
                   >= it.get("qty", 1) for it in items)
    out = {"pincode": pincode, "serviceable": bool(pin and pin["serviceable"]),
           "pin": pin, "stock_ok": stock_ok,
           "eta_min_days": pin["min_days"] if pin else None,
           "eta_max_days": pin["max_days"] if pin else None}
    if pin:
        earliest = today + timedelta(days=pin["min_days"])
        latest = today + timedelta(days=pin["max_days"])
        out["eta_earliest_date"] = earliest.isoformat()
        out["eta_latest_date"] = latest.isoformat()
        out["eta_label"] = f"{earliest.strftime('%d %b')}–{latest.strftime('%d %b')}"
        if deadline_iso:
            out["deadline_date"] = deadline_iso
            out["eta_date"] = latest.isoformat()
            out["deadline_missed"] = latest.isoformat() > deadline_iso
        elif max_eta_days is not None:
            out["deadline_days"] = max_eta_days
            out["deadline_missed"] = pin["max_days"] > max_eta_days
    ms = int((time.perf_counter() - t0) * 1000)
    trace.add(5, "check_stock_and_eta",
              {"pincode": pincode, "skus": [i.get("sku_id") for i in items[:5]],
               "max_eta_days": max_eta_days, "deadline_date": deadline_iso},
              {"serviceable": out["serviceable"], "stock_ok": stock_ok,
               "eta_min_days": out["eta_min_days"], "eta_max_days": out["eta_max_days"],
               "deadline_date": out.get("deadline_date"),
               "eta_date": out.get("eta_date"),
               "deadline_missed": out.get("deadline_missed")}, ms)
    return out


# --------------------------------------------------------------------------
# Skill 6: cart_commit_tx
# --------------------------------------------------------------------------
def commit_cart(*, idempotency_key, session_id, items, pincode,
                expected_total_paise, max_eta_days, customer_id,
                has_active_gold, use_gold, payment_status, max_budget_paise,
                trace: Trace) -> dict:
    t0 = time.perf_counter()
    trace.stage("commit", "Locking stock and confirming order")
    res = db.call("commit_cart_tx", [
        idempotency_key, str(session_id), json.dumps(items), pincode,
        int(expected_total_paise), int(max_eta_days), customer_id,
        bool(has_active_gold), bool(use_gold), payment_status,
        int(max_budget_paise) if max_budget_paise is not None else None,
    ])
    if res.get("status") == "COMMITTED":
        invalidate_stock()
    ms = int((time.perf_counter() - t0) * 1000)
    trace.add(6, "cart_commit_tx",
              {"idempotency_key": idempotency_key, "items": [
                  {"sku_id": i.get("sku_id"), "qty": i.get("qty", 1),
                   "lens_type": i.get("lens_type"), "wearer_id": i.get("wearer_id")}
                  for i in items], "pincode": pincode,
               "expected_total_paise": expected_total_paise,
               "use_gold": use_gold, "payment_status": payment_status},
              {k: res.get(k) for k in ("status", "reason", "cart_id", "total_paise",
                                       "final_payable_paise", "actual_total_paise",
                                       "idempotent_replay")},
              ms, guard_verdict=(res.get("reason") if res.get("status") == "ROLLED_BACK" else "PASS"))
    return res


# --------------------------------------------------------------------------
# FrameDNA rerank: relative deltas against the worn frame using the
# measured frame_geometry + frame_search_factors rows.
# --------------------------------------------------------------------------
_DNA_ROW_SQL = """
select g.sku_id, g.superellipse_n, g.aspect_ratio, g.upsweep_deg,
       g.rim_thickness_mm, g.frame_alpha_measured, g.measured_from_image,
       g.view_angle,
       f.shape_category, f.lab_primary, f.pastel_label, f.frame_alpha,
       f.transparent_frame, f.finish_type, f.embedding, f.hedge_intervals,
       f.relative_deltas,
       c.title, c.brand, c.model_name, c.price_paise, c.image_url,
       c.frame_color, c.frame_shape, c.frame_size, c.frame_type,
       c.frame_material, c.product_gender
from frame_geometry g
join frame_search_factors f on f.sku_id = g.sku_id
join catalog c on c.sku_id = g.sku_id
"""

_DNA_SHAPE_GROUPS = (
    {"round", "oval"},
    {"square", "rectangle"},
    {"cat-eye", "geometric"},
)
_DNA_ROUND_PREF = {"round": 1.0, "oval": 0.9, "cat-eye": 0.45, "geometric": 0.35,
                   "aviator": 0.3, "clubmaster": 0.2, "square": 0.15, "rectangle": 0.1}
_DNA_SQUARE_PREF = {"square": 1.0, "rectangle": 0.9, "clubmaster": 0.55,
                    "geometric": 0.5, "cat-eye": 0.35, "aviator": 0.3,
                    "oval": 0.15, "round": 0.1}
_DNA_PASTEL_SCORE = {"deep tone": 0.0, "warm mid-tone": 0.45, "cool mid-tone": 0.45,
                     "soft pastel": 0.8, "light pastel": 0.95, "sheer pastel": 1.0}
_DNA_TRAITS = ("rim", "roundness", "transparency", "lightness", "size",
               "pastel", "finish", "weight")


def _dna_num(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _dna_sim(diff, scale):
    return math.exp(-abs(float(diff)) / float(scale))


def _dna_width(row):
    rd = row.get("relative_deltas") or {}
    fw = rd.get("frame_width_mm") or {}
    try:
        return float(fw["catalogue_median"]) + float(fw["delta"])
    except (KeyError, TypeError, ValueError):
        return None


def _dna_weight(row):
    rd = row.get("relative_deltas") or {}
    wg = rd.get("weight_grams") or {}
    try:
        return float(wg["catalogue_median"]) + float(wg["delta"])
    except (KeyError, TypeError, ValueError):
        return None


def _dna_lab(row):
    try:
        l_val, a_val, b_val = row.get("lab_primary") or ()
    except (TypeError, ValueError):
        return None
    vals = (_dna_num(l_val), _dna_num(a_val), _dna_num(b_val))
    if any(v is None for v in vals):
        return None
    return vals


def _dna_cosine(a, b):
    if not a or not b or len(a) != len(b):
        return None
    try:
        dot = sum(float(x) * float(y) for x, y in zip(a, b))
        na = math.sqrt(sum(float(x) * float(x) for x in a))
        nb = math.sqrt(sum(float(y) * float(y) for y in b))
    except (TypeError, ValueError):
        return None
    if not na or not nb:
        return None
    return dot / (na * nb)


def _dna_label(delta):
    trait = delta.get("trait")
    direction = int(delta.get("direction") or 0)
    if delta.get("label"):
        return delta["label"]
    table = {
        ("rim", -1): "Thinner rim", ("rim", 1): "Thicker rim",
        ("roundness", 1): "Rounder shape", ("roundness", -1): "Squarer shape",
        ("transparency", 1): "More transparent", ("transparency", -1): "Less transparent",
        ("lightness", -1): "Darker color", ("lightness", 1): "Lighter color",
        ("size", -1): "Smaller fit", ("size", 1): "Wider fit",
        ("weight", -1): "Lighter weight", ("weight", 1): "Heavier weight",
        ("pastel", 1): "Softer pastel tone", ("pastel", -1): "Richer color",
        ("finish", 0): f"{str(delta.get('value') or 'Matte').title()} finish",
    }
    return table.get((trait, direction), str(trait or "FrameDNA nudge"))


def _normalize_dna_deltas(deltas):
    out = []
    for item in deltas or []:
        if isinstance(item, str):
            out.append({"trait": item, "direction": -1, "strength": 1.0})
            continue
        if not isinstance(item, dict):
            continue
        trait = str(item.get("trait") or "").strip().lower()
        if trait not in _DNA_TRAITS:
            continue
        direction = item.get("direction", item.get("dir", 0))
        if trait == "finish":
            direction = 0
        else:
            try:
                direction = int(direction or 0)
            except (TypeError, ValueError):
                direction = 0
            if direction == 0:
                continue
        try:
            strength = max(0.25, min(2.0, float(item.get("strength") or 1.0)))
        except (TypeError, ValueError):
            strength = 1.0
        nd = {"trait": trait, "direction": direction, "strength": strength}
        if trait == "finish":
            nd["value"] = "glossy" if str(item.get("value") or "").lower() == "glossy" else "matte"
        nd["label"] = _dna_label(nd)
        out.append(nd)
    return out


def dna_rerank(reference_sku, deltas, trace=None, *, pincode=None, limit=10,
               filters=None):
    """Re-rank real in-stock SKUs around a worn reference frame.

    Locks unmentioned traits to the reference, shifts each requested
    continuous dimension, hard-filters to ATP>0 SKUs, and down-weights
    unmeasured / non-front geometry rows when a geometry trait is requested.
    """
    t0 = time.perf_counter()
    ref_sku = str(reference_sku or "")
    ordered = _normalize_dna_deltas(deltas)
    if not ref_sku or not ordered:
        return {"error": "missing_reference_or_delta", "reference_sku": ref_sku,
                "deltas": ordered, "top_10_skus": []}
    ref = db.one(_DNA_ROW_SQL + " where g.sku_id = %s", [ref_sku])
    if not ref:
        return {"error": "reference_not_found", "reference_sku": ref_sku,
                "deltas": ordered, "top_10_skus": []}

    req = {}
    for d in ordered:
        req.setdefault(d["trait"], d)
    strict_geometry = any(k in req for k in ("rim", "roundness", "size"))

    ref_n = _dna_num(ref.get("superellipse_n"))
    ref_aspect = _dna_num(ref.get("aspect_ratio"))
    ref_rim = _dna_num(ref.get("rim_thickness_mm"))
    ref_width = _dna_width(ref)
    ref_weight = _dna_weight(ref)
    ref_lab = _dna_lab(ref)
    ref_l, ref_a, ref_b = ref_lab if ref_lab is not None else (None, None, None)
    ref_alpha = _dna_num(ref.get("frame_alpha")) or _dna_num(ref.get("frame_alpha_measured")) or 1.0
    ref_trans = bool(ref.get("transparent_frame"))
    ref_finish = (ref.get("finish_type") or "").lower()
    ref_shape = (ref.get("shape_category") or "").lower()
    ref_pastel = _DNA_PASTEL_SCORE.get((ref.get("pastel_label") or "").lower(), 0.3)

    ref_n_v = ref_n if ref_n is not None else 1.9
    ref_aspect_v = ref_aspect if ref_aspect is not None else 1.3
    ref_rim_v = ref_rim if ref_rim is not None else 2.0
    ref_width_v = ref_width if ref_width is not None else 138.0
    ref_weight_v = ref_weight if ref_weight is not None else 20.0
    ref_l_v = ref_l if ref_l is not None else 45.0
    ref_a_v = ref_a if ref_a is not None else 0.0
    ref_b_v = ref_b if ref_b is not None else 0.0

    weights = {"shape": 0.16, "n": 0.11, "aspect": 0.10, "rim": 0.09,
               "width": 0.11, "color": 0.16, "trans": 0.06, "finish": 0.05,
               "embed": 0.11, "pastel": 0.05, "weight": 0.0}
    if "roundness" in req:
        weights.update({"shape": 0.22, "n": 0.22, "aspect": 0.16})
    if "rim" in req:
        weights["rim"] = 0.30
    if "size" in req:
        weights["width"] = 0.32
    if "lightness" in req:
        weights["color"] = 0.30
    if "transparency" in req:
        weights["trans"] = 0.30
    if "pastel" in req:
        weights.update({"pastel": 0.24, "color": 0.18})
    if "finish" in req:
        weights["finish"] = 0.26
    if "weight" in req:
        weights["weight"] = 0.26
    total_weight = sum(weights.values())

    stock = stock_snapshot(pincode)
    filters = filters or {}
    f_colors = [c for c in (filters.get("colors") or []) if c]
    f_shapes = {str(s).lower() for s in (filters.get("shapes") or []) if s}
    f_type = (filters.get("frame_type") or "").strip().lower()
    f_gender = (filters.get("gender") or "").strip()
    f_material = filters.get("material")
    f_budget = filters.get("budget_paise")

    where = ["g.sku_id <> %s"]
    params = [ref_sku]
    if f_colors:
        patterns = []
        for fam in f_colors:
            patterns.extend(COLOR_FAMILY_SQL.get(fam, [f"%{str(fam).lower()}%"]))
        where.append("(" + " or ".join(["c.frame_color ilike %s"] * len(patterns)) + ")")
        params.extend(patterns)
    if f_shapes:
        where.append("lower(c.frame_shape) = any(%s)")
        params.append(sorted(f_shapes))
    if f_type:
        where.append("lower(c.frame_type) = %s")
        params.append(f_type)
    if f_gender:
        where.append(
            "(c.product_gender is null or c.product_gender = '' "
            "or lower(c.product_gender) = lower(%s) "
            "or lower(c.product_gender) = 'unisex')")
        params.append(f_gender)
    rows = db.query(_DNA_ROW_SQL + " where " + " and ".join(where), params)
    if f_material:
        rows = [r for r in rows
                if _material_match(r.get("frame_material"), f_material)]
    if f_budget is not None:
        affordable = [r for r in rows
                      if r.get("price_paise") is None or r["price_paise"] <= f_budget]
        if affordable:
            rows = affordable
    scored = []
    in_stock_candidates = 0
    for cand in rows:
        sku = cand["sku_id"]
        atp = int(stock.get(sku) or 0)
        if atp <= 0:
            continue
        in_stock_candidates += 1
        n = _dna_num(cand.get("superellipse_n"))
        aspect = _dna_num(cand.get("aspect_ratio"))
        rim = _dna_num(cand.get("rim_thickness_mm"))
        width = _dna_width(cand)
        weight_g = _dna_weight(cand)
        cand_lab_ok = _dna_lab(cand) is not None
        if "rim" in req and rim is None:
            continue
        if "roundness" in req and (n is None or aspect is None):
            continue
        if "size" in req and width is None:
            continue
        if "lightness" in req and not cand_lab_ok:
            continue
        if "weight" in req and weight_g is None:
            continue

        shape = (cand.get("shape_category") or "").lower()
        if "roundness" in req:
            direction = req["roundness"]["direction"]
            pref = _DNA_ROUND_PREF if direction > 0 else _DNA_SQUARE_PREF
            same = 1.0 if shape == ref_shape else 0.25
            sc_shape = 0.7 * pref.get(shape, 0.2) + 0.3 * same
        elif shape and shape == ref_shape:
            sc_shape = 1.0
        elif any(shape in grp and ref_shape in grp for grp in _DNA_SHAPE_GROUPS):
            sc_shape = 0.65
        else:
            sc_shape = 0.15

        if n is None:
            sc_n = 0.0 if "roundness" in req else 0.25
        elif "roundness" in req:
            direction = req["roundness"]["direction"]
            strength = req["roundness"]["strength"]
            step = 0.32 * strength
            target_n = (max(1.42, ref_n_v - step) if direction > 0
                        else min(2.8, ref_n_v + step))
            sc_n = _dna_sim(n - target_n, 0.28)
            wrong = (direction > 0 and n > ref_n_v + 0.02) or \
                    (direction < 0 and n < ref_n_v - 0.02)
            if wrong:
                sc_n *= 0.4 * _dna_sim(n - ref_n_v, 0.5)
        else:
            sc_n = _dna_sim(n - ref_n_v, 0.22)

        if aspect is None:
            sc_aspect = 0.0 if "roundness" in req else 0.25
        elif "roundness" in req:
            strength = req["roundness"]["strength"]
            target_aspect = 1.0 + max(0.0, ref_aspect_v - 1.0) * max(
                0.15, 1.0 - (0.65 if req["roundness"]["direction"] > 0 else 0.6) * strength)
            sc_aspect = _dna_sim(aspect - target_aspect, 0.22)
        else:
            sc_aspect = _dna_sim(aspect - ref_aspect_v, 0.22)

        if rim is None:
            sc_rim = 0.0 if "rim" in req else 0.2
        elif "rim" in req:
            direction = req["rim"]["direction"]
            strength = req["rim"]["strength"]
            factor = max(0.2, 1.0 - 0.5 * strength) if direction < 0 else 1.0 + 0.5 * strength
            target_rim = max(0.1, ref_rim_v * factor)
            sc_rim = _dna_sim(rim - target_rim, 0.65)
            wrong = (direction < 0 and rim > ref_rim_v) or (direction > 0 and rim < ref_rim_v)
            if wrong:
                sc_rim *= 0.35 * _dna_sim(rim - ref_rim_v, 0.8)
        else:
            sc_rim = _dna_sim(rim - ref_rim_v, 1.0)

        if width is None:
            sc_width = 0.0 if "size" in req else 0.25
        elif "size" in req:
            direction = req["size"]["direction"]
            strength = req["size"]["strength"]
            target_width = ref_width_v * (1.0 + direction * 0.06 * strength)
            sc_width = _dna_sim(width - target_width, 5.0)
            wrong = (direction < 0 and width > ref_width_v) or \
                    (direction > 0 and width < ref_width_v)
            if wrong:
                sc_width *= 0.35 * _dna_sim(width - ref_width_v, 10.0)
        else:
            sc_width = _dna_sim(width - ref_width_v, 8.0)

        cand_l = cand_a = cand_b = None
        if cand_lab_ok:
            cand_l, cand_a, cand_b = _dna_lab(cand)
        if cand_l is None or cand_a is None or cand_b is None:
            sc_color = 0.0 if "lightness" in req else 0.2
        else:
            if "lightness" in req:
                direction = req["lightness"]["direction"]
                strength = req["lightness"]["strength"]
                target_l = min(98.0, max(2.0, ref_l_v + direction * 12.0 * strength))
                sc_color = (0.65 * _dna_sim(cand_l - target_l, 9.0)
                            + 0.35 * _dna_sim(
                                math.hypot(cand_a - ref_a_v, cand_b - ref_b_v), 12.0))
                wrong = (direction < 0 and cand_l > ref_l_v + 1.5) or \
                        (direction > 0 and cand_l < ref_l_v - 1.5)
                if wrong:
                    sc_color *= 0.4 * _dna_sim(cand_l - ref_l_v, 14.0)
            else:
                de = math.sqrt((cand_l - ref_l_v) ** 2 + (cand_a - ref_a_v) ** 2
                               + (cand_b - ref_b_v) ** 2)
                sc_color = _dna_sim(de, 20.0)

        cand_pastel = _DNA_PASTEL_SCORE.get((cand.get("pastel_label") or "").lower(), 0.3)
        if "pastel" in req:
            sc_pastel = cand_pastel if req["pastel"]["direction"] > 0 else 1.0 - cand_pastel
        else:
            sc_pastel = max(0.0, 1.0 - abs(cand_pastel - ref_pastel) * 0.85)

        cand_trans = bool(cand.get("transparent_frame"))
        alpha = _dna_num(cand.get("frame_alpha")) or \
            _dna_num(cand.get("frame_alpha_measured")) or 1.0
        alpha_bonus = max(0.0, min(1.0, (1.02 - alpha) / 0.2))
        if "transparency" in req:
            if req["transparency"]["direction"] > 0:
                sc_trans = 1.0 if (ref_trans and cand_trans) else (
                    (0.82 if cand_trans else 0.05) + 0.18 * alpha_bonus)
            else:
                sc_trans = 1.0 if not cand_trans else 0.15
        else:
            sc_trans = (0.85 * (1.0 if cand_trans == ref_trans else 0.25)
                        + 0.15 * _dna_sim(alpha - ref_alpha, 0.06))

        finish = (cand.get("finish_type") or "").lower()
        if "finish" in req:
            sc_finish = 1.0 if finish == req["finish"].get("value") else 0.2
        else:
            sc_finish = 1.0 if (finish and finish == ref_finish) else 0.3

        if weight_g is None:
            sc_weight = 0.0 if "weight" in req else 0.4
        elif "weight" in req:
            direction = req["weight"]["direction"]
            strength = req["weight"]["strength"]
            target_weight = ref_weight_v * (1.0 + direction * 0.15 * strength)
            sc_weight = _dna_sim(weight_g - target_weight, 4.0)
            wrong = (direction < 0 and weight_g > ref_weight_v) or \
                    (direction > 0 and weight_g < ref_weight_v)
            if wrong:
                sc_weight *= 0.35
        else:
            sc_weight = _dna_sim(weight_g - ref_weight_v, 5.0)

        cos = _dna_cosine(cand.get("embedding"), ref.get("embedding"))
        sc_embed = max(0.0, cos) if cos is not None else 0.4

        comps = {"shape": sc_shape, "n": sc_n, "aspect": sc_aspect,
                 "rim": sc_rim, "width": sc_width, "color": sc_color,
                 "trans": sc_trans, "finish": sc_finish, "embed": sc_embed,
                 "pastel": sc_pastel, "weight": sc_weight}
        score = sum(weights[k] * comps[k] for k in weights) / total_weight
        if strict_geometry:
            if not cand.get("measured_from_image"):
                score *= 0.6
            if (cand.get("view_angle") or "").lower() != "front":
                score *= 0.85

        reasons = [d["label"] for d in ordered]
        if "roundness" not in req and sc_shape >= 0.65:
            reasons.append("Similar shape")
        if "lightness" not in req and sc_color >= 0.55:
            reasons.append("Similar color")
        if "finish" not in req and sc_finish == 1.0:
            reasons.append("Similar finish")
        if "transparency" not in req and cand_trans == ref_trans and cand_trans:
            reasons.append("Similar transparency")
        if strict_geometry and not cand.get("measured_from_image"):
            reasons.append("Approx. geometry")
        reasons.append("In stock")

        delta_out = {}
        if ref_n is not None and n is not None:
            delta_out["superellipse_n"] = round(n - ref_n, 3)
        if ref_aspect is not None and aspect is not None:
            delta_out["aspect_ratio"] = round(aspect - ref_aspect, 3)
        if ref_rim is not None and rim is not None:
            delta_out["rim_thickness_mm"] = round(rim - ref_rim, 2)
        if ref_width is not None and width is not None:
            delta_out["frame_width_mm"] = round(width - ref_width, 1)
        if ref_l is not None and cand_l is not None:
            delta_out["lightness"] = round(cand_l - ref_l, 1)

        scored.append({
            "sku_id": sku,
            "title": cand.get("title") or cand.get("model_name") or sku,
            "brand": cand.get("brand"),
            "model_name": cand.get("model_name"),
            "image": f"/frames/{sku}.webp",
            "image_url": cand.get("image_url"),
            "price_paise": cand.get("price_paise"),
            "shape": cand.get("shape_category") or cand.get("frame_shape"),
            "frame_color": cand.get("frame_color"),
            "frame_size": cand.get("frame_size"),
            "frame_type": cand.get("frame_type"),
            "atp_qty": atp,
            "score": round(score, 4),
            "match_pct": max(1, min(99, int(round(score * 100)))),
            "explanation": " \u00b7 ".join(reasons),
            "reasons": reasons,
            "delta": delta_out,
            "measured_from_image": bool(cand.get("measured_from_image")),
            "view_angle": cand.get("view_angle"),
            "metrics": {
                "superellipse_n": n,
                "aspect_ratio": aspect,
                "rim_thickness_mm": rim,
                "frame_width_mm": round(width, 1) if width is not None else None,
                "lightness": round(cand_l, 1) if cand_l is not None else None,
                "transparent": cand_trans,
                "finish_type": finish or None,
            },
        })

    scored.sort(key=lambda r: (-r["score"], r["sku_id"]))
    top = scored[:max(1, int(limit))]
    ms = int((time.perf_counter() - t0) * 1000)
    if trace is not None:
        trace.stage("dna", "Re-ranking frames by FrameDNA")
        trace.add(3, "dna_rerank",
                  {"reference_sku": ref_sku, "deltas": ordered, "pincode": pincode},
                  {"reference_sku": ref_sku, "strict_geometry": strict_geometry,
                   "in_stock_candidates": in_stock_candidates,
                   "top_skus": [r["sku_id"] for r in top],
                   "scores": [r["score"] for r in top]}, ms)
    return {
        "reference_sku": ref_sku,
        "reference": {
            "sku_id": ref_sku,
            "title": ref.get("title"),
            "shape": ref_shape or None,
            "superellipse_n": ref_n,
            "aspect_ratio": ref_aspect,
            "rim_thickness_mm": ref_rim,
            "frame_width_mm": round(ref_width, 1) if ref_width is not None else None,
            "lightness": round(ref_l, 1) if ref_l is not None else None,
            "transparent": ref_trans,
            "finish_type": ref_finish or None,
        },
        "deltas": ordered,
        "strict_geometry": strict_geometry,
        "in_stock_candidates": in_stock_candidates,
        "top_10_skus": top,
    }


# --------------------------------------------------------------------------
# Legacy single-shot session used by /shop and /cart/commit compatibility.
# --------------------------------------------------------------------------
def run_session(query: str, pincode: str | None = None):
    trace = Trace()
    slots = intent.parse(query)
    if not slots["product_mentioned"] or not pincode:
        trace.add(1, "intent_compiler", {"message": query[:200]}, {"clarify": True}, 1)
        question = ("What kind of frame are you looking for, and which delivery PIN "
                    "code should I check?")
        return {"status": "CLARIFY", "question": question, "llm_calls": 0,
                "session_id": None}
    lens_type = "ZERO_POWER"
    if slots.get("blue_cut"):
        lens_type = "BLUE_CUT"
    elif slots.get("other_lens"):
        lens_type = slots["other_lens"]
    search = {
        "frame_size": slots.get("frame_size"), "shapes": slots.get("shapes"),
        "colors": slots.get("colors"), "gender": slots.get("gender"),
        "material": slots.get("material"), "frame_type": slots.get("frame_type"),
        "lightweight": slots.get("lightweight", False),
        "exclude_sunglasses": not bool(re.search(r"sunglass", query, re.I)),
    }
    cands = filter_catalog(search, trace, limit=40)
    if not cands:
        return {"status": "CLARIFY", "question": "No frames matched. Try different filters.",
                "llm_calls": 0, "session_id": None}
    prices = price_candidates(cands[:20], lens_type, 1, False, trace)
    budget = slots.get("budget_paise")
    feasible = []
    for cand in cands[:20]:
        p = prices.get(cand["sku_id"]) or {}
        if p.get("error"):
            continue
        if budget is None or (p.get("subtotal_paise") or p["total_paise"]) <= budget:
            feasible.append((cand, p))
    if not feasible:
        return {"status": "CLARIFY",
                "question": "No frames fit under the budget for this lens type.",
                "llm_calls": 0, "session_id": None}
    pick, pricing = feasible[0]
    eta = check_stock_and_eta(pincode, [{"sku_id": pick["sku_id"], "qty": 1,
                                         "atp_qty": pick["atp_qty"]}],
                              trace, max_eta_days=14)
    rules = load_rules()
    g = guard.guard_quote(
        pricing=pricing, budget_paise=budget, pin_row=eta["pin"],
        max_eta_days=14, stock_ok=eta["stock_ok"], gold_consent=False,
        has_active_gold=False, payment_status="UNPAID",
        cod_max_paise=rules["cod_max_paise"])
    session_id = db.one(
        "insert into sessions (user_ref) values ('legacy') returning session_id::text")["session_id"]
    trace.session_id = session_id
    trace.flush()
    if g["verdict"] == "VETO":
        return {"status": "GUARD_VETO", "violations": g["violations"],
                "llm_calls": 0, "session_id": session_id}
    return {
        "status": "READY", "session_id": session_id, "sku_id": pick["sku_id"],
        "title": pick["title"], "total_paise": pricing["total_paise"],
        "pricing": pricing, "guard_verdict": "PASS", "llm_calls": 0,
        "eta_max_days": eta["eta_max_days"], "eta_label": eta.get("eta_label"),
    }


# ---------------------------------------------------------------------------
# FrameDNA / ontology semantic search: joins geometry + search factors once
# and ranks all 757 SKUs with the deterministic hybrid scorer.
# ---------------------------------------------------------------------------
import app.style_graph as style_graph  # noqa: E402

_ONTOLOGY_SQL = """
select c.sku_id, c.title, c.brand, c.model_name, c.price_paise, c.image_url,
 c.frame_color, c.frame_shape, c.frame_size, c.frame_type, c.frame_material,
 c.product_gender, c.classification, c.rating,
 nullif(c.raw->>'catalog_frame_width_mm','')::float as frame_width_mm,
 nullif(c.raw->>'catalog_lens_width_mm','')::float as lens_width_mm,
 nullif(c.raw->>'catalog_bridge_mm','')::float as bridge_mm,
 nullif(c.raw->>'catalog_temple_length_mm','')::float as temple_mm,
 f.shape_category, f.pastel_label, f.lab_primary, f.finish_type,
 f.transparent_frame, f.style_tags, f.multilingual_aliases, f.hedge_intervals,
 f.embedding,
 g.superellipse_n, g.aspect_ratio, g.upsweep_deg, g.rim_thickness_mm,
 g.frame_alpha_measured, coalesce(g.measured_from_image,false) as measured_from_image
from catalog c
left join frame_search_factors f on f.sku_id = c.sku_id
left join frame_geometry g on g.sku_id = c.sku_id
"""
_ONTOLOGY_ROWS: dict = {"at": 0.0, "rows": None}
_ONTOLOGY_TTL_S = 300.0


def load_ontology_rows(force: bool = False) -> list:
    now = time.time()
    if not force and _ONTOLOGY_ROWS["rows"] is not None and now - _ONTOLOGY_ROWS["at"] < _ONTOLOGY_TTL_S:
        return _ONTOLOGY_ROWS["rows"]
    rows = db.query(_ONTOLOGY_SQL)
    _ONTOLOGY_ROWS["at"] = now
    _ONTOLOGY_ROWS["rows"] = rows
    return rows


def _hard_filter_ontology_rows(rows: list, filters: dict) -> list:
    facets = filters.get("facets") if isinstance(filters.get("facets"), dict) else {}
    shapes = {style_graph.canonical_shape(s) or str(s).lower()
              for s in _listify(facets.get("shapes") or filters.get("frame_shape"))}
    colors = {str(c).lower() for c in
              _listify(facets.get("colors") or filters.get("frame_color"))}
    mats = {style_graph.canonical_material(m) or str(m)
            for m in _listify(facets.get("materials") or filters.get("frame_material"))}
    rims = {style_graph.canonical_rim(r) or str(r)
            for r in _listify(facets.get("rims") or filters.get("frame_type"))}
    sizes = {str(s).lower() for s in
             _listify(facets.get("sizes") or filters.get("frame_size"))}
    genders = {str(g).lower() for g in
               _listify(facets.get("genders") or filters.get("gender"))}
    out = []
    for r in rows:
        if shapes and style_graph.row_shape(r) not in shapes:
            continue
        if colors:
            fam = style_graph.color_family_of_row(r)
            cname = str(r.get("frame_color") or "").lower()
            if not any((c in cname) or (c == fam) for c in colors):
                continue
        if mats:
            mat = str(r.get("frame_material") or "").lower()
            if mat not in {m.lower() for m in mats}:
                if not (("metal" in {m.lower() for m in mats}) and mat in style_graph.METAL_MATERIALS):
                    continue
        if rims:
            if str(r.get("frame_type") or "") not in rims:
                continue
        if sizes and str(r.get("frame_size") or "").lower() not in sizes:
            continue
        if genders:
            pg = str(r.get("product_gender") or "").lower()
            ok = False
            for g in genders:
                if g in ("men", "women", "boys", "girls"):
                    ok = ok or pg in (g, "unisex")
                else:
                    ok = ok or pg == g
            if not ok:
                continue
        out.append(r)
    return out


# Relaxation ladder used when the stacked filters match nothing: drop the
# softest soft facet first, then the hardest hard filter (shape before colour).
_RELAX_LADDER = (
    ("archetypes", None, "archetype"),
    ("vibes", None, "vibe"),
    ("occasions", None, "occasion"),
    ("shapes", "frame_shape", "shape"),
    ("colors", "frame_color", "colour"),
    ("materials", "frame_material", "material"),
    ("rims", "frame_type", "rim type"),
    ("sizes", "frame_size", "size"),
    ("genders", "gender", "gender"),
)


def _relax_filters_until_match(pool: list, filters: dict) -> tuple[list, list[str]]:
    trial = dict(filters)
    dropped: list[str] = []
    for facet, hard_key, label in _RELAX_LADDER:
        if hard_key is None:
            continue
        facets = trial.get("facets")
        has_hard = bool(_listify(trial.get(hard_key)))
        has_facet = isinstance(facets, dict) and bool(_listify(facets.get(facet)))
        if not (has_hard or has_facet):
            continue
        trial.pop(hard_key, None)
        if has_facet:
            trial["facets"] = {k: v for k, v in facets.items() if k != facet}
        rows = _hard_filter_ontology_rows(pool, trial)
        dropped.append(label)
        if rows:
            return rows, dropped
    return [], dropped


def semantic_search(filters: dict, trace: Trace, *, stock=None, limit: int = 10,
                    appearance: dict | None = None, message: str = "",
                    selected_sku: str | None = None,
                    reference_embedding: list | None = None,
                    relax: dict | None = None) -> list:
    """Hybrid lexical + ontology + continuous + embedding ranking over all
    catalogue SKUs, hard-filtered to in-stock rows."""
    t0 = time.perf_counter()
    trace.stage("style_graph", "Matching style, occasion and comfort traits")
    filters = filters or {}
    ontology = filters.get("ontology") or {}
    facets = filters.get("facets") if isinstance(filters.get("facets"), dict) else {}
    continuous = dict(filters.get("continuous_targets") or {})
    avoids = list(ontology.get("explicit_avoids") or []) + list(filters.get("explicit_avoids") or [])
    vector = style_graph.resolve_ontology({
        "occasion_nodes": ontology.get("occasion_nodes") or facets.get("occasions") or [],
        "vibe_nodes": ontology.get("vibe_nodes") or facets.get("vibes") or [],
        "archetype_nodes": ontology.get("archetype_nodes") or facets.get("archetypes") or [],
        "functional_nodes": ontology.get("functional_nodes") or [],
    }, avoids)
    rows = load_ontology_rows()
    snap = stock if stock is not None else stock_snapshot()
    pool = []
    for r in rows:
        item = dict(r)
        item["atp_qty"] = int(snap.get(item["sku_id"], 0) or 0)
        pool.append(item)
    filtered = _hard_filter_ontology_rows(pool, filters)
    dropped: list[str] = []
    if filtered:
        pool = filtered
    else:
        relaxed_rows, dropped = _relax_filters_until_match(pool, filters)
        if relaxed_rows:
            pool = relaxed_rows
    if relax is not None:
        relax["dropped"] = dropped
    if appearance is None:
        appearance = {}
    ref_emb = reference_embedding
    if ref_emb is None and selected_sku and any(
            k in (message or "").lower() for k in ("like this", "similar", "this frame")):
        seed = next((r for r in pool if r["sku_id"] == selected_sku), None)
        if seed and isinstance(seed.get("embedding"), (list, tuple)):
            ref_emb = list(seed["embedding"])
    ranked = style_graph.rank_rows(
        pool, vector, continuous, message=message, appearance=appearance,
        require_in_stock=True, limit=max(limit, 24), reference_embedding=ref_emb)
    ms = int((time.perf_counter() - t0) * 1000)
    trace.add(5, "style_graph_search", {
        "ontology": {k: ontology.get(k) for k in ("occasion_nodes", "vibe_nodes", "archetype_nodes", "functional_nodes")},
        "avoids": avoids, "continuous": continuous,
        "hard_filters": {k: filters.get(k) for k in ("frame_shape", "frame_color", "frame_material", "frame_type", "frame_size", "gender") if filters.get(k)},
        "relaxed_dropped": dropped,
    }, {
        "count": len(ranked), "in_stock_pool": sum(1 for r in pool if r["atp_qty"] > 0),
        "top": [{"sku_id": r["sku_id"], "score": r.get("_match_score"),
                 "match_pct": r.get("match_pct")} for r in ranked[:limit]],
        "lens_suggestion": vector.get("suggested_lens_addon"),
    }, ms=ms)
    return ranked
