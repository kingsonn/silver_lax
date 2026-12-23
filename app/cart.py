"""Session shopping bag (cart): pure helpers over sessions.state["cart"].

The bag is persisted in Postgres inside the session row's JSONB state, so it
survives turns, reloads, chat/voice switches and server restarts. Delivery PIN
is shared on the session; every line carries its own lens type, prescription
and optional wearer label so one order can cover several people.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

# Lens types that need prescription values (SPH/CYL/AXIS/PD).
PRESCRIPTION_LENSES = frozenset({
    "SINGLE_VISION", "SINGLE_VISION_BLUE_CUT", "BIFOCAL", "PROGRESSIVE",
})

LENS_WORDS = (
    ("SINGLE_VISION_BLUE_CUT", r"single\s*vision.{0,15}blue|blue.{0,15}single\s*vision"),
    ("BIFOCAL", r"\bbifocal\b"),
    ("PROGRESSIVE", r"\bprogressive\b"),
    ("SINGLE_VISION", r"\bsingle\s*vision\b|\bpower\s*lens\b|\bprescription\s+lens\b"),
    ("BLUE_CUT", r"\bblue[\s-]*cut\b|\bblue\s*light\b|\bblue\b.*\blens\b"),
    ("ANTI_GLARE", r"\banti[\s-]*glare\b|\banti[\s-]*reflective\b"),
    ("PHOTOCHROMIC", r"\bphotochromic\b|\bphoto\s*chromic\b|\btransition\b"),
    ("ZERO_POWER", r"\bzero[\s-]*power\b|\bzero[\s-]*cut\b|\bplano\b|\bno\s*power\b"),
    ("PRESCRIPTION", r"\bprescription\b|\bwith\s+rx\b|\bpower\b"),
)

_STOP = {
    "the", "a", "an", "this", "that", "one", "it", "frame", "frames", "glasses",
    "from", "my", "cart", "bag", "basket", "remove", "delete", "drop", "take",
    "out", "of", "off", "please", "item", "product", "products", "in", "to",
    "add", "put", "and", "for", "on", "with", "get", "rid", "me", "new",
}

_ORDINALS = {
    "first": 1, "1st": 1, "one": 1, "second": 2, "2nd": 2, "two": 2,
    "third": 3, "3rd": 3, "three": 3, "fourth": 4, "4th": 4, "four": 4,
    "fifth": 5, "5th": 5, "five": 5, "last": -1, "latest": -1,
}


def lens_from_text(text: str) -> str | None:
    q = (text or "").lower()
    for lens, pattern in LENS_WORDS:
        if re.search(pattern, q):
            return lens
    return None


def needs_rx(lens_type: str | None) -> bool:
    return bool(lens_type) and lens_type in PRESCRIPTION_LENSES


def items(state: dict) -> list[dict]:
    cart = state.get("cart")
    return cart if isinstance(cart, list) else []


def count(state: dict) -> int:
    return sum(int(i.get("qty") or 1) for i in items(state))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_item(row: dict, *, lens_type: str | None = None,
               rx: dict | None = None, wearer_label: str | None = None) -> dict:
    return {
        "sku_id": row["sku_id"],
        "title": row.get("title") or row["sku_id"],
        "brand": row.get("brand"),
        "shape": row.get("frame_shape"),
        "color": row.get("frame_color"),
        "image_url": row.get("image_url"),
        "frame_paise": int(row.get("price_paise") or row.get("frame_paise") or 0),
        "lens_type": lens_type,
        "rx": rx,
        "wearer_label": wearer_label or "you",
        "qty": 1,
        "added_at": _now(),
    }


def add_item(state: dict, row: dict, *, lens_type: str | None = None,
             rx: dict | None = None, wearer_label: str | None = None) -> dict:
    """Append a line (or bump qty when the exact same config is already in)."""
    cart = state.setdefault("cart", [])
    if not isinstance(cart, list):
        cart = []
        state["cart"] = cart
    seq = int(state.get("cart_seq") or 0) + 1
    state["cart_seq"] = seq
    for line in cart:
        if (line.get("sku_id") == row["sku_id"]
                and (line.get("lens_type") or None) == (lens_type or None)
                and (line.get("rx") or None) == (rx or None)
                and (line.get("wearer_label") or "you") == (wearer_label or "you")):
            line["qty"] = int(line.get("qty") or 1) + 1
            return line
    line = build_item(row, lens_type=lens_type, rx=rx,
                      wearer_label=wearer_label)
    line["id"] = f"c{seq}"
    cart.append(line)
    return line


def parse_selector(text: str) -> dict:
    """Selector from natural language: position, id, 'all', 'last' or words."""
    q = (text or "").lower().strip()
    sel: dict = {"all": False, "index": None, "id": None, "words": [],
                 "context": False}
    if re.search(r"\b(all|every|everything|everyone|whole|entire|both)\b", q):
        sel["all"] = True
    m = re.search(r"\b(?:item|number|product|line)\s*#?(\d+)\b|#(\d+)\b", q)
    if m:
        sel["index"] = int(m.group(1) or m.group(2))
    m = re.search(r"\bc(\d+)\b", q)
    if m:
        sel["id"] = f"c{m.group(1)}"
    if sel["index"] is None and sel["id"] is None and not sel["all"]:
        for word, idx in _ORDINALS.items():
            if re.search(rf"\b{word}\b", q):
                if idx == -1:
                    sel["last"] = True
                else:
                    sel["index"] = idx
                break
        else:
            if re.search(r"\b(this|it|that)\b", q):
                sel["context"] = True
            words = [w for w in re.findall(r"[a-z0-9]+", q) if w not in _STOP]
            sel["words"] = words
    return sel


def resolve(state: dict, selector: dict, *, context_id: str | None = None) -> list[dict]:
    cart = items(state)
    if not cart:
        return []
    if selector.get("all"):
        return list(cart)
    if selector.get("id"):
        hit = [i for i in cart if i.get("id") == selector["id"]]
        if hit:
            return hit
    if selector.get("index") is not None:
        idx = int(selector["index"]) - 1
        if 0 <= idx < len(cart):
            return [cart[idx]]
        return []
    if selector.get("last"):
        return [cart[-1]]
    if selector.get("context"):
        hit = [i for i in cart if i.get("id") == context_id] if context_id else []
        return hit or [cart[-1]]
    words = [w for w in selector.get("words") or []]
    if words:
        scored = []
        for i in cart:
            hay = " ".join(str(i.get(k) or "") for k in
                           ("sku_id", "title", "brand", "shape", "color",
                            "wearer_label")).lower()
            hits = sum(1 for w in words if w in hay)
            if hits:
                scored.append((hits, i))
        if scored:
            best = max(h[0] for h in scored)
            return [i for h, i in scored if h == best]
    return []


def remove(state: dict, selector: dict, *, context_id: str | None = None) -> list[dict]:
    targets = resolve(state, selector, context_id=context_id)
    if not targets:
        return []
    ids = {t.get("id") for t in targets}
    state["cart"] = [i for i in items(state) if i.get("id") not in ids]
    return targets


def apply_rx(state: dict, rx: dict, *, selector: dict | None = None,
             context_id: str | None = None) -> list[dict]:
    selector = selector or {"all": True}
    targets = resolve(state, selector, context_id=context_id)
    touched = []
    for line in targets:
        line["rx"] = rx
        line["rx_mode"] = "new_rx"
        if not line.get("lens_type") or not needs_rx(line.get("lens_type")):
            line["lens_type"] = "SINGLE_VISION"
        touched.append(line)
    return touched


def apply_lens(state: dict, lens_type: str, *, selector: dict | None = None,
               context_id: str | None = None) -> list[dict]:
    selector = selector or {"all": True}
    targets = resolve(state, selector, context_id=context_id)
    touched = []
    for line in targets:
        line["lens_type"] = lens_type
        if not needs_rx(lens_type):
            line["rx"] = None
            line["rx_mode"] = None
        touched.append(line)
    return touched


def rx_summary(rx) -> str | None:
    if not rx:
        return None
    if rx == "ON_FILE":
        return "saved prescription"
    if not isinstance(rx, dict):
        return None
    def _side(side):
        s = rx.get(f"{side}_sph")
        if s is None:
            return None
        parts = [f"SPH {float(s):+.2f}"]
        c = rx.get(f"{side}_cyl")
        if c not in (None, 0, 0.0):
            parts.append(f"CYL {float(c):+.2f}")
            ax = rx.get(f"{side}_axis")
            if ax is not None:
                parts.append(f"AXIS {int(ax)}")
        return " ".join(parts)
    r, l = _side("od"), _side("os")
    out = []
    if r:
        out.append(f"R {r}")
    if l:
        out.append(f"L {l}")
    if rx.get("pd_mm") is not None:
        out.append(f"PD {rx['pd_mm']}")
    return ", ".join(out) or None


def card(state: dict, *, lens_labels: dict | None = None,
         prices: dict | None = None, pincode: str | None = None) -> dict:
    """Chat-renderable cart card. Prices come from the live pricing skill."""
    cart = items(state)
    lens_labels = lens_labels or {}
    prices = prices or {}
    out_items = []
    subtotal = 0
    for idx, line in enumerate(cart, start=1):
        lt = line.get("lens_type")
        lens_label = lens_labels.get(lt, lt) if lt else "Choose lens at checkout"
        priced = prices.get(line.get("id")) or {}
        line_total = priced.get("total_paise")
        if line_total is None:
            line_total = int(line.get("frame_paise") or 0) * int(line.get("qty") or 1)
        subtotal += int(line_total)
        out_items.append({
            "id": line.get("id"),
            "num": idx,
            "sku_id": line["sku_id"],
            "title": line.get("title") or line["sku_id"],
            "brand": line.get("brand"),
            "shape": line.get("shape"),
            "color": line.get("color"),
            "image_url": line.get("image_url"),
            "lens_type": lt,
            "lens_label": lens_label,
            "rx": bool(line.get("rx")),
            "rx_summary": rx_summary(line.get("rx")),
            "wearer_label": line.get("wearer_label") or "you",
            "qty": int(line.get("qty") or 1),
            "frame_paise": int(line.get("frame_paise") or 0),
            "total_paise": int(line_total),
            "lens_chosen": bool(lt),
        })
    n = count(state)
    if not cart:
        question = ("Your bag is empty. Tell me a frame you like (or say "
                    "'add this to my bag' while viewing one) and I'll keep it here.")
    else:
        bits = []
        for it in out_items:
            detail = it["lens_label"]
            if it.get("rx_summary"):
                detail += f" · Rx: {it['rx_summary']}"
            if it["wearer_label"] and it["wearer_label"] != "you":
                detail += f" · for {it['wearer_label']}"
            bits.append(f"{it['num']}. {it['title']} — {detail}")
        pin_txt = f" Deliver to PIN {pincode}." if pincode else ""
        question = (f"Your bag has {n} item{'s' if n != 1 else ''}: "
                    + "; ".join(bits) + "." + pin_txt
                    + " Say 'checkout' to place the order, or tell me what to "
                      "remove or change.")
    return {
        "type": "cart",
        "question": question,
        "items": out_items,
        "count": n,
        "subtotal_paise": subtotal,
        "pincode": pincode or state.get("pincode"),
        "can_checkout": bool(cart),
        "missing": [],
        "locked": {k: state.get(k) for k in ("pincode", "deadline_iso")
                   if state.get(k)},
    }
