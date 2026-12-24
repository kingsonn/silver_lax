"""Typed turn plans and the pure state reducer for the ordering agent.

Three layers:
1. compile_plan(): deterministic slots (with the existing LLM fallback already
   folded into slots) -> strict TurnPlan.
2. reduce_state(): pure (prev_state, turn_plan, mirror_context) -> new_state
   with separate durable `user_facts` and ephemeral `search_filters`.
3. app/agent.py dispatches skills off the TurnPlan act.
"""
from __future__ import annotations

import copy
import re
from datetime import date
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

import app.style_graph as style_graph

Act = Literal["BROWSE", "REFINE_DELTA", "CHECK_FACT", "ORDER", "CONFIRM",
              "CANCEL", "CLARIFY", "CHITCHAT", "CART"]
CartOp = Literal["add", "view", "remove", "clear", "checkout", "multi_buy",
                 "apply_rx", "set_lens"]
ScopeOp = Literal["REPLACE_SEARCH", "NARROW_SEARCH", "CLEAR_FILTER", "NONE"]
FactTarget = Literal["delivery_eta", "stock", "price_quote", "rx_compat",
                     "offers"]


_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_HINGLISH_WORD_RE = re.compile(
    r"\b(?:aap|aapka|aapki|aapke|aapko|nahi|nahin|kya|mujhe|samajh|bata|"
    r"batayein|karenge|karna|dijiye|chahiye|hai|hain|kaise|wala|wale|"
    r"matlab|kijiye|hoga|hogi|milega|milegi)\b", re.I)


def _reply_language_ok(text: Optional[str], message: Optional[str]) -> bool:
    """Drop LLM reply text that switches language away from a Latin-script
    English message (Hindi script or romanised Hindi when the user wrote none)."""
    if not text:
        return True
    msg = message or ""
    if _DEVANAGARI_RE.search(msg):
        return True
    if _DEVANAGARI_RE.search(text):
        return False
    if _HINGLISH_WORD_RE.search(text) and not _HINGLISH_WORD_RE.search(msg):
        return False
    return True


class TurnPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    act: Act = "CHITCHAT"
    scope_op: ScopeOp = "NONE"
    fact_target: Optional[FactTarget] = None
    search_patch: dict[str, Any] = Field(default_factory=dict)
    facet_ops: dict[str, Any] = Field(default_factory=dict)
    user_patch: dict[str, Any] = Field(default_factory=dict)
    explicit_keeps: list[str] = Field(default_factory=list)
    remove_filters: list[str] = Field(default_factory=list)
    remove_values: dict[str, list[str]] = Field(default_factory=dict)
    occasion_nodes: list[str] = Field(default_factory=list)
    vibe_nodes: list[str] = Field(default_factory=list)
    archetype_nodes: list[str] = Field(default_factory=list)
    functional_nodes: list[str] = Field(default_factory=list)
    explicit_avoids: list[str] = Field(default_factory=list)
    frame_shape: list[str] = Field(default_factory=list)
    frame_color: list[str] = Field(default_factory=list)
    frame_material: list[str] = Field(default_factory=list)
    rim_type: list[str] = Field(default_factory=list)
    continuous_targets: dict[str, Any] = Field(default_factory=dict)
    cart_op: Optional[CartOp] = None
    cart_qty: Optional[int] = None
    cart_all: bool = False
    cart_selector: Optional[str] = None
    reply_summary: Optional[str] = None


_SEARCH_FILTER_KEYS = ("frame_shape", "frame_color", "frame_material",
                       "frame_size", "frame_type", "style_deltas", "gender",
                       "ontology", "continuous_targets", "explicit_avoids")
_USER_FACT_KEYS = ("pincode", "city", "rx_mode", "rx_values", "budget_inr",
                   "deadline_days", "delivery_flexible", "appearance",
                   "selected_sku")

_LEGACY_FILTER_MAP = {
    "shapes": "frame_shape",
    "colors": "frame_color",
    "material": "frame_material",
    "frame_size": "frame_size",
    "frame_type": "frame_type",
    "dna_delta": "style_deltas",
    "gender": "gender",
}
_FILTER_TO_LEGACY = {
    "frame_shape": "shapes",
    "frame_color": "colors",
    "frame_material": "material",
    "frame_size": "frame_size",
    "frame_type": "frame_type",
    "gender": "gender",
}

# Typed facet schema. AND across facets, OR inside one facet. The legacy
# flat filter keys stay in sync for readers that predate the facet store.
FACET_FIELDS = ("colors", "shapes", "rims", "materials", "sizes", "genders",
                "occasions", "vibes", "archetypes", "avoids")
_FACET_LEGACY = {
    "colors": "frame_color",
    "shapes": "frame_shape",
    "rims": "frame_type",
    "materials": "frame_material",
    "sizes": "frame_size",
    "genders": "gender",
    "avoids": "explicit_avoids",
}
_FACET_ONTOLOGY = {
    "occasions": "occasion_nodes",
    "vibes": "vibe_nodes",
    "archetypes": "archetype_nodes",
}
_FACET_SINGLE_LEGACY = {"rims", "materials", "sizes", "genders"}
_FACET_LEGACY_TO_FACET = {v: k for k, v in _FACET_LEGACY.items()}
_FACET_ONTOLOGY_TO_FACET = {v: k for k, v in _FACET_ONTOLOGY.items()}


def _facet_values(raw: Any) -> list[str]:
    if raw in (None, "", False):
        return []
    seq = raw if isinstance(raw, (list, tuple, set)) else [raw]
    out: list[str] = []
    for v in seq:
        s = str(v).strip()
        if s and s not in out:
            out.append(s)
    return out


def empty_facets() -> dict[str, list[str]]:
    return {f: [] for f in FACET_FIELDS}


def facets_from_filters(filters: Optional[dict]) -> dict[str, list[str]]:
    """Typed facet view of search_filters (legacy keys and `facets` merged)."""
    filters = filters or {}
    stored = filters.get("facets") if isinstance(filters.get("facets"), dict) else {}
    ont = filters.get("ontology") if isinstance(filters.get("ontology"), dict) else {}
    out = empty_facets()
    for f in FACET_FIELDS:
        if f in _FACET_LEGACY:
            raw = filters.get(_FACET_LEGACY[f])
        else:
            raw = ont.get(_FACET_ONTOLOGY[f])
        out[f] = _facet_values(raw) or _facet_values(stored.get(f))
    return out


def sync_facets(filters: dict, facets: dict[str, list[str]]) -> dict:
    """Mirror the canonical facet dict into the legacy keys readers use."""
    ont = dict(filters.get("ontology") or {})
    for f in FACET_FIELDS:
        vals = _facet_values(facets.get(f))
        if f in _FACET_LEGACY:
            key = _FACET_LEGACY[f]
            if not vals:
                filters.pop(key, None)
            elif f in _FACET_SINGLE_LEGACY:
                filters[key] = vals[0]
            else:
                filters[key] = vals
            continue
        key = _FACET_ONTOLOGY[f]
        if vals:
            ont[key] = vals
        else:
            ont.pop(key, None)
    if ont:
        filters["ontology"] = ont
    else:
        filters.pop("ontology", None)
    stored = {f: list(facets[f]) for f in FACET_FIELDS if facets.get(f)}
    if stored:
        filters["facets"] = stored
    else:
        filters.pop("facets", None)
    return filters


def build_facet_ops(patch: Optional[dict], remove_filters, remove_values,
                    explicit_keeps, scope_op: str, message: str = "",
                    prev_filters: Optional[dict] = None) -> dict:
    """Per-field facet delta for one turn: set / add / remove / clear."""
    patch = patch or {}
    ops: dict[str, Any] = {}
    sets: dict[str, list[str]] = {}
    for k, v in patch.items():
        if k in _FACET_LEGACY_TO_FACET:
            vals = _facet_values(v)
            if vals:
                sets[_FACET_LEGACY_TO_FACET[k]] = vals
        elif k == "ontology" and isinstance(v, dict):
            for ok, ov in v.items():
                facet = _FACET_ONTOLOGY_TO_FACET.get(ok)
                vals = _facet_values(ov)
                if facet and vals:
                    sets[facet] = vals
    if sets:
        additive = bool(re.search(r"\b(also|as\s+well|too|plus|and\s+also|add)\b",
                                  message or "", re.I))
        prev = facets_from_filters(prev_filters)
        if additive and scope_op != "REPLACE_SEARCH":
            added = {f: v for f, v in sets.items() if prev.get(f)}
            rest = {f: v for f, v in sets.items() if f not in added}
            if added:
                ops["add"] = added
            if rest:
                ops["set"] = rest
        else:
            ops["set"] = sets
    clear_fields: list[str] = []
    remove: dict[str, list[str]] = {}
    for k, vals in (remove_values or {}).items():
        facet = _FACET_LEGACY_TO_FACET.get(k) or _FACET_ONTOLOGY_TO_FACET.get(k)
        vals = _facet_values(vals)
        if facet and vals:
            remove.setdefault(facet, []).extend(vals)
    for fn in remove_filters or []:
        if fn == "ontology":
            onto_targets = [f for f in ("occasions", "vibes", "archetypes")
                            if f in remove]
            clear_fields.extend(onto_targets or ("occasions", "vibes", "archetypes"))
        elif fn in _FACET_LEGACY_TO_FACET:
            clear_fields.append(_FACET_LEGACY_TO_FACET[fn])
    if clear_fields:
        ops["clear"] = list(dict.fromkeys(clear_fields))
    if remove:
        ops["remove"] = remove
    if scope_op == "REPLACE_SEARCH":
        keep: list[str] = []
        for k in explicit_keeps or []:
            if k == "ontology":
                keep.extend(("occasions", "vibes", "archetypes"))
            elif k in _FACET_LEGACY_TO_FACET:
                keep.append(_FACET_LEGACY_TO_FACET[k])
        ops["clear_others"] = True
        ops["keep"] = list(dict.fromkeys(keep))
    return ops


def _apply_facet_ops(facets: dict[str, list[str]], ops: dict) -> dict[str, list[str]]:
    out = {f: list(facets.get(f) or []) for f in FACET_FIELDS}
    if ops.get("clear_others"):
        keep = set(ops.get("keep") or [])
        for f in FACET_FIELDS:
            if f not in keep:
                out[f] = []
    for f in ops.get("clear") or []:
        if f in out:
            out[f] = []
    for f, vals in (ops.get("remove") or {}).items():
        if f in out:
            want = {str(v).strip().lower() for v in vals or []}
            out[f] = [x for x in out[f] if str(x).strip().lower() not in want]
    for f, vals in (ops.get("set") or {}).items():
        if f in out and vals:
            out[f] = _facet_values(vals)
    for f, vals in (ops.get("add") or {}).items():
        if f in out and vals:
            seen = {x.lower() for x in out[f]}
            for v in _facet_values(vals):
                if v.lower() not in seen:
                    out[f].append(v)
                    seen.add(v.lower())
    return out

_DELIVERY_Q_RE = re.compile(
    r"\b(?:will|would|do|does|can|could)\b[^.?!]{0,50}\b(?:deliver(?:ed|y)?|ship(?:ped)?)\b"
    r"|\b(?:deliver|delivery|ship)\s+to\s+[A-Za-z]"
    r"|\b(?:is|are)\s+(?:this|it|that|the\s+frame)\b[^.?!]{0,30}\b(?:in\s+stock|available)\b",
    re.I)
_CITY_RE = re.compile(r"\b(?:to|in|at)\s+([A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})?)\b")
_NOT_CITY = {"the", "this", "that", "stock", "today", "tomorrow", "friday",
             "saturday", "sunday", "monday", "tuesday", "wednesday", "thursday",
             "my", "your", "home", "office", "me", "us"}
_REPLACE_RE = re.compile(
    r"^\s*(?:i\s+want|i\s+need|i'd\s+like|show\s+me|find\s+me|looking\s+for|"
    r"give\s+me|browse|search\s+for)\b", re.I)
_EDIT_RE = re.compile(
    r"\b(actually|instead|also|too|make\s+(?:it|them)|keep|change|switch|"
    r"thinner|thicker|rounder|squarer|smaller|wider|transparent|darker|lighter)\b",
    re.I)
_KEEP_RE = re.compile(r"\bkeep\s+(?:the\s+|my\s+)?([a-z][a-z -]{1,24})", re.I)
_COLOR_WORDS = ("black", "blue", "brown", "gold", "silver", "grey", "gray",
                "clear", "tortoise", "red", "pink", "green", "gunmetal")
_SHAPE_WORDS = ("aviator", "rectangle", "round", "square", "cat eye", "cat-eye",
                "oval", "geometric", "clubmaster")
_FILTER_WORDS = ("rimless", "full rim", "half rim", "metal", "acetate",
                 "titanium", "tr90", "narrow", "medium", "wide")
_CANCEL_RE = re.compile(r"\b(cancel|never\s*mind|stop|forget\s+(?:it|that))\b", re.I)
_CLEAR_RE = re.compile(r"\b(clear|reset|remove)\s+(?:the\s+)?(?:filters?|search)\b", re.I)
_ORDER_RE = re.compile(
    r"\b(order|buy|checkout|place\s+(?:the\s+|my\s+)?order|confirm\s+order|"
    r"check\s+price|checkout)\b", re.I)
_PRICE_Q_RE = re.compile(r"\b(how\s+much|price|cost|total)\b", re.I)
_STOCK_Q_RE = re.compile(r"\b(in\s+stock|available|stock)\b", re.I)
_RX_Q_RE = re.compile(r"\b(prescription|rx)\b.*\b(support|compatible|allowed|work)\b", re.I)


def _parse_city(message: str):
    for m in _CITY_RE.finditer(message or ""):
        cand = m.group(1).strip()
        if cand.lower() not in _NOT_CITY:
            return cand
    return None


def _explicit_keeps(message: str) -> list[str]:
    keeps: list[str] = []
    for m in _KEEP_RE.finditer(message or ""):
        phrase = m.group(1).lower()
        if any(w in phrase for w in _COLOR_WORDS):
            keeps.append("frame_color")
        if any(w in phrase for w in _SHAPE_WORDS) or "shape" in phrase:
            keeps.append("frame_shape")
        if any(w in phrase for w in _FILTER_WORDS):
            for w in _FILTER_WORDS:
                if w in phrase:
                    keys = ("frame_type" if "rim" in w else
                            "frame_size" if w in ("narrow", "medium", "wide") else
                            "frame_material")
                    if keys not in keeps:
                        keeps.append(keys)
    return keeps


def _search_patch_from_slots(slots: dict) -> dict:
    patch: dict[str, Any] = {}
    if slots.get("shapes"):
        patch["frame_shape"] = [str(s).lower() for s in slots["shapes"]]
    elif slots.get("frame_shape"):
        patch["frame_shape"] = [str(slots["frame_shape"]).lower()]
    if slots.get("colors"):
        patch["frame_color"] = [str(c).lower() for c in slots["colors"]]
    elif slots.get("frame_color"):
        patch["frame_color"] = [str(slots["frame_color"]).lower()]
    if slots.get("material"):
        patch["frame_material"] = slots["material"]
    if slots.get("frame_size"):
        patch["frame_size"] = slots["frame_size"]
    if slots.get("frame_type"):
        patch["frame_type"] = slots["frame_type"]
    if slots.get("gender"):
        patch["gender"] = slots["gender"]
    if slots.get("dna_delta"):
        patch["style_deltas"] = list(slots["dna_delta"])
    return patch


def _user_patch_from_slots(slots: dict, message: str, today: date) -> dict:
    patch: dict[str, Any] = {}
    if slots.get("pincode"):
        patch["pincode"] = slots["pincode"]
    city = _parse_city(message)
    if city:
        patch["city"] = city
    if slots.get("budget_inr") is not None:
        patch["budget_inr"] = int(slots["budget_inr"])
    elif slots.get("budget_paise") is not None:
        patch["budget_inr"] = int(round(slots["budget_paise"] / 100))
    if slots.get("deadline_iso"):
        try:
            d = date.fromisoformat(str(slots["deadline_iso"])[:10])
            patch["deadline_days"] = max(0, (d - today).days)
        except Exception:
            pass
    elif slots.get("delivery_flexible") or slots.get("delivery_anytime"):
        patch["delivery_flexible"] = True
    if slots.get("zero_power") or slots.get("rx_mode") == "ZERO_POWER":
        patch["rx_mode"] = "ZERO_POWER"
    elif slots.get("rx") or slots.get("rx_mode") == "PRESCRIPTION":
        patch["rx_mode"] = "PRESCRIPTION"
    if slots.get("rx"):
        patch["rx_values"] = slots["rx"]
    if slots.get("selected_sku"):
        patch["selected_sku"] = slots["selected_sku"]
    return patch


_BUY_INTENT_RE = re.compile(
    r"^\s*(?:i\s+want|i\s+need|i'd\s+like|i\s+would\s+like|buy|order|purchase)\b"
    r"|\b(mujhe|chahiye|chaiye)\b", re.I)


from app.cart import lens_from_text as _lens_from_text

_CART_NOUN = r"(?:cart|bag|basket)"
_CART_ADD_RE = re.compile(
    r"\b(?:add|put|save|stash|throw|drop|move)\b[^.?!]{0,60}\b(?:to|in|into)\s+"
    r"(?:my\s+|the\s+)?" + _CART_NOUN + r"\b"
    r"|\b(?:add|put|save)\s+(?:it|this|that|them|these)?\s*(?:to\s+)?(?:my\s+|the\s+)?"
    + _CART_NOUN + r"\b"
    r"|\b(?:bag|cart)\s+(?:it|this|that|them|these)\b"
    r"|\b(?:cart|bag)\s*me\b"
    r"|\b(?:add|put|daal|daalo)\b[^.?!]{0,40}\b(?:cart|bag)\s*me\b",
    re.I)
_CART_CLEAR_RE = re.compile(
    r"\b(?:clear|empty|reset|wipe|remove\s+all|delete\s+all|throw\s+away)\b"
    r"[^.?!]{0,30}\b" + _CART_NOUN + r"\b", re.I)
_CART_VIEW_RE = re.compile(
    r"\b(?:show|view|see|open|display|check|list|what(?:'s| is| are)\s+(?:in|inside)|"
    r"what\s+do\s+i\s+have\s+in)\b[^.?!]{0,25}\b(?:my\s+|the\s+)?" + _CART_NOUN + r"\b"
    r"|\bmy\s+" + _CART_NOUN + r"\b"
    r"|\b" + _CART_NOUN + r"\s+(?:contents|items|summary)\b", re.I)
_CART_CHECKOUT_RE = re.compile(
    r"\b(?:check\s*out|checkout|finali[sz]e\s+(?:the\s+|my\s+)?(?:order|cart|bag)?|"
    r"place\s+(?:the\s+|my\s+)?order|complete\s+(?:the\s+|my\s+)?order|"
    r"order\s+(?:my\s+|the\s+)?(?:cart|bag|everything|all)|"
    r"buy\s+(?:everything|all)(?:\s+in\s+(?:my\s+|the\s+)?(?:cart|bag))?|"
    r"pay\s+for\s+(?:my\s+|the\s+)?(?:cart|bag|order|everything|all))\b", re.I)
_CART_REMOVE_CART_RE = re.compile(
    r"\b(?:remove|delete|drop|take\s+out|get\s+rid\s+of|throw\s+out)\b[^.?!]{0,80}"
    r"\b(?:from|out\s+of|off)\s+(?:my\s+|the\s+)?" + _CART_NOUN + r"\b", re.I)
_CART_REMOVE_ITEM_RE = re.compile(
    r"\b(?:remove|delete|drop|take\s+out)\b[^.?!]{0,50}"
    r"(?:\bitem\s*#?\d+\b|\bthe\s+\w+\s+(?:one|frame|pair|product|glasses)\b|"
    r"\bthe\s+(?:first|second|third|fourth|last|other)\s+(?:one|frame|item)\b|"
    r"\b(?:this|that)\s+(?:item|one|frame)\b)", re.I)
_CART_MULTI_RE = re.compile(
    r"\b(?:buy|order|get|purchase|take)\s+(?:a\s+)?(two|three|four|five|\d+)\s+"
    r"(?:more\s+)?(?:frames?|pairs?|glasses|spectacles|eyeglasses|specs)\b", re.I)
_CART_WANT_N_RE = re.compile(
    r"\b(?:want|wanna|need|would\s+like|'d\s+like)\s+(?:to\s+(?:buy|order|get|take)\s+)?"
    r"(?:a\s+)?(two|three|four|five|\d+)\s+(?:more\s+)?"
    r"(?:frames?|pairs?|glasses|spectacles|eyeglasses|specs)\b", re.I)
_APPLY_ALL_RE = re.compile(
    r"\b(?:apply|use|set|put|copy|give|same)\b[^.?!]{0,50}\b(?:all|every|everyone|both|each|whole|entire)\b"
    r"|\b(?:to|for)\s+all\s+(?:the\s+|my\s+)?(?:products?|items?|frames?|glasses|people|persons|cart|bag)\b",
    re.I)
_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
              "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def apply_all_phrase(message: str) -> bool:
    return bool(_APPLY_ALL_RE.search(message or ""))


def _parse_cart_intent(message: str, slots: dict, state: dict) -> dict | None:
    q = (message or "").lower().strip()
    if not q:
        return None
    has_cart = bool(state.get("cart"))
    mentions_cart = bool(re.search(_CART_NOUN, q))
    if _CART_ADD_RE.search(q):
        return {"op": "add", "selector": message}
    if _CART_CLEAR_RE.search(q):
        return {"op": "clear", "selector": message}
    if _CART_CHECKOUT_RE.search(q):
        awaiting = state.get("awaiting")
        cart_checkout = bool(state.get("cart_checkout"))
        direct_pending = awaiting in ("details", "confirm") and not cart_checkout
        if mentions_cart or (has_cart and not direct_pending):
            return {"op": "checkout", "selector": message}
        if has_cart and re.search(r"\b(check\s*out|checkout|finali[sz]e|"
                                  r"order\s+(?:my\s+|the\s+)?(?:cart|bag|everything|all)|"
                                  r"buy\s+(?:everything|all))\b", q):
            return {"op": "checkout", "selector": message}
    m = _CART_MULTI_RE.search(q) or _CART_WANT_N_RE.search(q)
    if m and not re.search(r"\b(?:show|find|browse|search|suggest|see)\b", q):
        raw_n = m.group(1)
        n = _NUM_WORDS.get(raw_n, None)
        if n is None:
            try:
                n = int(raw_n)
            except (TypeError, ValueError):
                n = None
        if n and n >= 2:
            return {"op": "multi_buy", "qty": min(int(n), 10), "selector": message}
    if _CART_REMOVE_CART_RE.search(q) or (
            has_cart and _CART_REMOVE_ITEM_RE.search(q)
            and not re.search(r"\b(?:show|find|browse|search|filter)\b", q)):
        return {"op": "remove", "selector": message}
    if _CART_VIEW_RE.search(q):
        return {"op": "view", "selector": message}
    if has_cart:
        rx_signal = bool(slots.get("rx") or slots.get("rx_mode")
                         or slots.get("prescription_lens"))
        lens = _lens_from_text(q)
        if rx_signal and _APPLY_ALL_RE.search(q):
            return {"op": "apply_rx", "all": True, "selector": message}
        if lens and re.search(r"\b(change|set|make|switch|use|update|put|replace|apply|give)\b", q):
            all_sel = bool(re.search(r"\b(all|every|everything|both|whole)\b", q))
            return {"op": "set_lens", "all": all_sel, "lens": lens,
                    "selector": message}
    return None


def compile_plan(message: str, slots: dict, state: dict,
                 today: Optional[date] = None,
                 llm_turn: Optional[dict] = None) -> TurnPlan:
    """Compile deterministic slots plus a validated LLM turn (if any) into a
    strict TurnPlan. The deterministic parser owns exact facts (PIN, budget,
    dates, Rx, SKU, buttons); the LLM/deterministic ontology layer owns
    occasions, vibes, functional needs, avoids and continuous targets."""
    msg = message or ""
    q = msg.lower().strip()
    today = today or date.today()
    state = state or {}

    det = style_graph.extract_intent(msg)
    llm = style_graph.normalise_turn(llm_turn) if llm_turn else None

    def _merged(key: str) -> list:
        lv = list((llm or {}).get(key) or [])
        dv = list(det.get(key) or [])
        out = list(lv)
        for x in dv:
            if x not in out:
                out.append(x)
        return out

    vocab = style_graph.load_vocab()
    occasion_nodes = _merged("occasion_nodes")
    vibe_nodes = _merged("vibe_nodes")
    archetype_nodes = _merged("archetype_nodes")
    functional_nodes = _merged("functional_nodes")
    explicit_avoids = _merged("explicit_avoids")
    frame_shape = [s for s in (style_graph.canonical_shape(x, vocab)
                               for x in _merged("frame_shape")) if s]
    # "Oval face" describes the wearer, never a frame shape — drop LLM shapes
    # that only appear next to "face" in the message.
    face_shape_words = {m.group(1).lower() for m in re.finditer(
        r"\b(oval|round|square|heart|diamond|oblong|rectangular|rectangle|"
        r"triangular|triangle)\s+(?:shaped\s+)?face\b", q)}
    if face_shape_words:
        frame_shape = [
            s for s in frame_shape
            if not (str(s).lower() in face_shape_words and not re.search(
                r"\b" + re.escape(str(s).lower())
                + r"\b(?!\s+(?:shaped\s+)?face)", q))]
    frame_color = list(dict.fromkeys(str(c).lower() for c in _merged("frame_color")))
    frame_material = []
    for m in _merged("frame_material"):
        cm = style_graph.canonical_material(m, vocab) or (m if isinstance(m, str) else None)
        if cm and cm not in frame_material:
            frame_material.append(cm)
    rim_type = []
    for r in _merged("rim_type"):
        cr = style_graph.canonical_rim(r, vocab) or (r if isinstance(r, str) else None)
        if cr and cr not in rim_type:
            rim_type.append(cr)
    continuous: dict = {}
    continuous.update(det.get("continuous_targets") or {})
    continuous.update((llm or {}).get("continuous_targets") or {})
    reply_summary = (llm or {}).get("reply_summary") or det.get("reply_summary")
    if not _reply_language_ok(reply_summary, message):
        reply_summary = None

    search_patch = _search_patch_from_slots(slots)
    # Hedged continuous asks ("barely pink transparent", "between round and
    # square") are scored on continuous axes, not trapped as exact strings.
    if continuous.get("superellipse_n") and not (
            (llm or {}).get("frame_shape") or det.get("frame_shape")):
        search_patch.pop("frame_shape", None)
        frame_shape = []
    if continuous.get("color_family") and not (
            (llm or {}).get("frame_color") or det.get("frame_color")):
        search_patch.pop("frame_color", None)
        frame_color = []
    if frame_shape:
        base_shapes = list(search_patch.get("frame_shape") or [])
        for s in frame_shape:
            if s not in base_shapes:
                base_shapes.append(s)
        search_patch["frame_shape"] = base_shapes
    if frame_color:
        base_colors = list(search_patch.get("frame_color") or [])
        for c in frame_color:
            if c not in base_colors:
                base_colors.append(c)
        search_patch["frame_color"] = base_colors
    if frame_material and not search_patch.get("frame_material"):
        search_patch["frame_material"] = frame_material[0]
    if rim_type and not search_patch.get("frame_type"):
        search_patch["frame_type"] = rim_type[0]
    ontology: dict[str, Any] = {}
    if occasion_nodes:
        ontology["occasion_nodes"] = occasion_nodes
    if vibe_nodes:
        ontology["vibe_nodes"] = vibe_nodes
    if archetype_nodes:
        ontology["archetype_nodes"] = archetype_nodes
    if functional_nodes:
        ontology["functional_nodes"] = functional_nodes
    # "Remove the party thing" drops the named facet value instead of re-adding it.
    ontology_removals: dict[str, list[str]] = {}
    if re.search(
            r"\b(remove|drop|delete|clear|forget|ignore|take\s+off|stop|"
            r"no\s+more|don'?t\s+want|do\s+not\s+want|no\s+longer)\b", q):
        for field in ("occasion_nodes", "vibe_nodes", "archetype_nodes"):
            vals = ontology.pop(field, None)
            if vals:
                ontology_removals[field] = list(vals)
    if ontology:
        search_patch["ontology"] = ontology
    if explicit_avoids:
        search_patch["explicit_avoids"] = explicit_avoids
    if continuous:
        search_patch["continuous_targets"] = continuous
    has_semantic = bool(ontology or explicit_avoids or continuous)

    # Negated values ("not square", "without blue") must neither stay in the
    # positive patch nor silently survive as filters.
    neg_values: dict[str, list[str]] = {}
    for src in (det.get("negated_values"), slots.get("negated_values")):
        if not isinstance(src, dict):
            continue
        for k, vals in src.items():
            bucket = neg_values.setdefault(k, [])
            for v in vals or []:
                lv = str(v).strip().lower()
                if lv and lv not in bucket:
                    bucket.append(lv)
    if neg_values.get("frame_shape"):
        neg_shapes = set(neg_values["frame_shape"])
        frame_shape = [s for s in frame_shape if str(s).lower() not in neg_shapes]
        if "frame_shape" in search_patch:
            left = [s for s in search_patch["frame_shape"]
                    if str(s).lower() not in neg_shapes]
            if left:
                search_patch["frame_shape"] = left
            else:
                search_patch.pop("frame_shape", None)
    if neg_values.get("frame_color"):
        neg_colors = set(neg_values["frame_color"])
        frame_color = [c for c in frame_color if str(c).lower() not in neg_colors]
        if "frame_color" in search_patch:
            left = [c for c in search_patch["frame_color"]
                    if str(c).lower() not in neg_colors]
            if left:
                search_patch["frame_color"] = left
            else:
                search_patch.pop("frame_color", None)
    for field, bucket in (("frame_material", frame_material),
                          ("frame_type", rim_type), ("frame_size", None)):
        negs = {str(v).lower() for v in neg_values.get(field) or []}
        if not negs:
            continue
        if field in search_patch:
            cur = search_patch[field]
            cur_list = cur if isinstance(cur, list) else [cur]
            left = [x for x in cur_list if str(x).lower() not in negs]
            if left:
                search_patch[field] = left if isinstance(cur, list) else left[0]
            else:
                search_patch.pop(field, None)
        if bucket is not None:
            bucket[:] = [x for x in bucket if str(x).lower() not in negs]
    remove_filters = [k for k in (slots.get("filter_removals") or [])
                      + ((llm or {}).get("remove_filters") or [])
                      if k in _SEARCH_FILTER_KEYS]
    remove_filters = list(dict.fromkeys(remove_filters))
    remove_values = copy.deepcopy(neg_values)
    for k, vals in ontology_removals.items():
        bucket = remove_values.setdefault(k, [])
        for v in vals:
            if v not in bucket:
                bucket.append(v)
    for k, vals in ((llm or {}).get("remove_values") or {}).items():
        if k in _SEARCH_FILTER_KEYS:
            bucket = remove_values.setdefault(k, [])
            for v in vals or []:
                lv = str(v).strip().lower()
                if lv and lv not in bucket:
                    bucket.append(lv)
    # A pure "remove the colour filter" / "not blue" turn drops fields only.
    pure_removal = bool((remove_filters or remove_values) and not search_patch)

    user_patch = _user_patch_from_slots(slots, msg, today)
    if llm:
        for k, v in (llm.get("user_patch") or {}).items():
            if v is not None and k not in user_patch:
                user_patch[k] = v
    keeps = _explicit_keeps(msg)
    for k in (llm or {}).get("explicit_keeps") or []:
        if k not in keeps:
            keeps.append(k)

    plan_kw = dict(
        occasion_nodes=occasion_nodes, vibe_nodes=vibe_nodes,
        archetype_nodes=archetype_nodes,
        functional_nodes=functional_nodes, explicit_avoids=explicit_avoids,
        frame_shape=frame_shape, frame_color=frame_color,
        frame_material=frame_material, rim_type=rim_type,
        continuous_targets=continuous, reply_summary=reply_summary,
        remove_filters=remove_filters, remove_values=remove_values,
    )

    def make(act: str, scope_op: str, fact_target: Optional[str] = None):
        patch = search_patch if act in ("BROWSE", "REFINE_DELTA", "ORDER") else {}
        ops = build_facet_ops(patch, remove_filters, remove_values, keeps,
                              scope_op, q, state.get("search_filters"))
        return TurnPlan(act=act, scope_op=scope_op, fact_target=fact_target,
                        search_patch=copy.deepcopy(patch),
                        facet_ops=ops,
                        user_patch=user_patch, explicit_keeps=keeps, **plan_kw)

    if _CANCEL_RE.search(q):
        return make("CANCEL", "CLEAR_FILTER")
    if slots.get("affirmative") and (
            state.get("awaiting") == "confirm" or state.get("cart_checkout")
            and state.get("basket")):
        return make("CONFIRM", "NONE")
    # --- shopping bag (cart) intents, before generic filter/order parsing ---
    cart_det = _parse_cart_intent(msg, slots, state)
    llm_act = (llm or {}).get("act")
    cart_op = (cart_det or {}).get("op")
    if not cart_op and llm_act == "CART":
        llm_op = (llm or {}).get("cart_op")
        has_cart = bool(state.get("cart"))
        mentions_bag = bool(re.search(_CART_NOUN, q))
        wants_add = llm_op == "add" and (
            mentions_bag or slots.get("selected_sku")
            or slots.get("use_context_sku"))
        if wants_add:
            cart_op = "add"
        elif has_cart and llm_op in (
                "view", "remove", "clear", "checkout", "multi_buy",
                "apply_rx", "set_lens"):
            cart_op = llm_op
        elif has_cart:
            cart_op = "view"
    if cart_op:
        plan = make("CART", "NONE")
        plan.cart_op = cart_op
        qty = (cart_det or {}).get("qty") or (llm or {}).get("cart_qty")
        if qty:
            try:
                qty = max(1, min(int(qty), 10))
            except (TypeError, ValueError):
                qty = None
        plan.cart_qty = qty
        plan.cart_all = bool((cart_det or {}).get("all")
                             or (llm or {}).get("cart_all"))
        sel = (cart_det or {}).get("selector") or (llm or {}).get("cart_selector") or msg
        plan.cart_selector = str(sel)[:300]
        return plan
    if _CLEAR_RE.search(q):
        return make("BROWSE", "CLEAR_FILTER")
    if pure_removal:
        has_filters = bool(state.get("search_filters") or state.get("shapes")
                           or state.get("colors"))
        return make("REFINE_DELTA" if has_filters else "BROWSE", "CLEAR_FILTER")

    # CHECK_FACT: one precise fact, never an order. A delivery edit is never
    # a question even though it contains the words "delivery to".
    delivery_edit = bool(
        user_patch.get("deadline_days") is not None
        or user_patch.get("delivery_flexible")
        or (slots.get("edit") and (slots.get("deadline_iso")
                                   or slots.get("delivery_flexible"))))
    delivery_q = bool(_DELIVERY_Q_RE.search(msg)) and not delivery_edit
    if not search_patch and not slots.get("dna_delta"):
        if delivery_q:
            return make("CHECK_FACT", "NONE", "delivery_eta")
        if slots.get("offers_question") or slots.get("gold_question"):
            return make("CHECK_FACT", "NONE", "offers")
        if _RX_Q_RE.search(q):
            return make("CHECK_FACT", "NONE", "rx_compat")
        if _STOCK_Q_RE.search(q) and (state.get("selected_sku")
                                      or slots.get("selected_sku")
                                      or slots.get("use_context_sku")):
            return make("CHECK_FACT", "NONE", "stock")
        if _PRICE_Q_RE.search(q) and (state.get("selected_sku")
                                      or slots.get("selected_sku")):
            return make("CHECK_FACT", "NONE", "price_quote")

    # ORDER: explicit order verbs, worn-frame check, confirm/payment turns,
    # or supplying missing details while an order is pending.
    awaiting = state.get("awaiting")
    if (slots.get("use_context_sku") or slots.get("selection_ordinal")
            or slots.get("payment_status") or slots.get("basket_choice")
            or slots.get("gold_choice")
            or (awaiting in ("details", "confirm")
                and not (_REPLACE_RE.search(q)
                         and (search_patch or slots.get("dna_delta")))
                and (user_patch or slots.get("lens_type")
                     or slots.get("blue_cut") or slots.get("zero_power")
                     or slots.get("frame_type") or slots.get("rx_mode")
                     or slots.get("prescription_lens") or slots.get("other_lens")
                     or slots.get("rx") or slots.get("frame_size")
                     or slots.get("delivery_flexible") or slots.get("budget_any")
                     or slots.get("face_shape") or slots.get("complexion")
                     or slots.get("gender") or slots.get("material")
                     or slots.get("lightweight") or slots.get("use_case")))
            or (_ORDER_RE.search(q) and not slots.get("dna_delta")
                and not delivery_q)
            or bool(slots.get("wearers"))
            or (search_patch and user_patch.get("budget_inr") is not None
                and ("deadline_days" in user_patch or "rx_mode" in user_patch))):
        if slots.get("affirmative") and awaiting != "confirm" and not (
                slots.get("use_context_sku") or slots.get("selected_sku")):
            pass
        else:
            return make("ORDER", "NARROW_SEARCH")

    if slots.get("dna_delta"):
        return make("REFINE_DELTA", "NARROW_SEARCH")

    # LLM-owned acts for open-ended natural language (validated enums only)
    llm_act = (llm or {}).get("act")
    if llm_act == "CHECK_FACT":
        ft = (llm or {}).get("fact_target")
        if not ft:
            if delivery_q:
                ft = "delivery_eta"
            elif slots.get("offers_question") or slots.get("gold_question"):
                ft = "offers"
        if ft:
            return make("CHECK_FACT", "NONE", ft)
    if llm_act == "ORDER":
        return make("ORDER", "NARROW_SEARCH")
    if llm_act == "CONFIRM":
        return make("CONFIRM", "NONE")
    if llm_act == "CLARIFY" and not has_semantic and not search_patch:
        return make("CLARIFY", "NONE")

    if search_patch or has_semantic or slots.get("product_mentioned"):
        refine_ref = bool(re.search(
            r"\b(also|too|as well|keep|same|but|instead|only|make\s+(?:it|them)|"
            r"change|more)\b", q)) and bool(state.get("search_filters"))
        explicit_search = bool(re.search(
            r"\b(frames?|glasses|spectacles|sunglass(?:es)?|eyewear|shapes?|"
            r"styles?|types?|designs?|models?|collection)\b", q))
        # A lens/power detail alone ("Zero power lenses.") is a buying detail,
        # not a new search — keep the active shape/colour/size filters.
        lens_only = (not search_patch and not has_semantic
                     and bool(re.search(
                         r"\b(zero[\s-]?power|blue[\s-]?cut|single\s+vision|"
                         r"bifocal|progressive|prescription|power|lens(?:es)?)\b", q)))
        if lens_only and not explicit_search and state.get("search_filters") \
                and not re.search(
                    r"\b(new|different|another|other|from\s+scratch|"
                    r"start\s+over|show|browse|all)\b", q):
            return make("ORDER" if awaiting == "details" else "BROWSE", "NONE")
        if explicit_search and not _EDIT_RE.search(q) and not refine_ref:
            act = "BROWSE"
        elif llm_act in ("BROWSE", "REFINE_DELTA"):
            act = llm_act
        elif has_semantic:
            act = "REFINE_DELTA" if refine_ref else "BROWSE"
        elif _EDIT_RE.search(q) and not _REPLACE_RE.search(q):
            act = "REFINE_DELTA"
        else:
            act = "BROWSE"
        # purchase language with a budget/deadline stays in the buying flow so
        # exact variables (PIN, Rx, delivery date) are collected
        if act == "BROWSE" and _BUY_INTENT_RE.search(q) and (
                user_patch.get("budget_inr") is not None
                or user_patch.get("deadline_days") is not None):
            return make("ORDER", "NARROW_SEARCH")
        # Attribute-only updates ("show me something blue in color") stack on
        # the active search instead of wiping shape/ontology filters.
        attr_only = bool(
            search_patch and not has_semantic
            and state.get("search_filters")
            and set(search_patch) <= {"frame_shape", "frame_color",
                                      "frame_material", "frame_size",
                                      "frame_type"}
            and not re.search(
                r"\b(frames?|glasses|spectacles|sunglass(?:es)?|eyewear|"
                r"shapes?|styles?|types?|designs?|models?|collection|new|"
                r"different|another|other|from\s+scratch|start\s+over)\b", q))
        if attr_only:
            act = "REFINE_DELTA"
        llm_scope = (llm or {}).get("scope_op")
        has_filters = bool(state.get("search_filters"))
        reset_search = bool(re.search(
            r"\b(new|fresh|reset|start\s+over|start\s+fresh|from\s+scratch|"
            r"clear\s+(?:it\s+)?all|browse\s+all|show\s+me\s+(?:all|everything))\b", q))
        explicit_reset = bool(re.search(
            r"\b(only|new|fresh|reset|start\s+over|from\s+scratch)\b", q))
        _ont_patch = (search_patch or {}).get("ontology")
        new_semantic = isinstance(_ont_patch, dict) and any(
            k in _ont_patch for k in ("occasion_nodes", "vibe_nodes",
                                      "archetype_nodes"))
        if llm_scope == "REPLACE_SEARCH" and (
                explicit_reset or not has_filters or new_semantic):
            scope = "REPLACE_SEARCH"
        elif has_filters and explicit_reset:
            scope = "REPLACE_SEARCH"
        elif act == "REFINE_DELTA":
            scope = "NARROW_SEARCH"
        elif llm_scope == "CLEAR_FILTER":
            scope = "CLEAR_FILTER"
        elif has_filters and not reset_search:
            # Sticky facet stack: a new browse replaces only the facets it names.
            scope = "NARROW_SEARCH"
        else:
            scope = "REPLACE_SEARCH"
        return make(act, scope)

    if slots.get("greeting"):
        return make("CHITCHAT", "NONE")
    return make("CHITCHAT", "NONE")


def _normalise_legacy(prev: dict):
    user_facts = dict(prev.get("user_facts") or {})
    filters = dict(prev.get("search_filters") or {})
    # Always backfill durable facts that only exist as flat legacy slots; a
    # non-empty user_facts dict used to block this and lose the PIN after Rx.
    for k in ("pincode", "selected_sku", "appearance"):
        if prev.get(k) not in (None, "", {}) and not user_facts.get(k):
            user_facts[k] = copy.deepcopy(prev[k])
    if not prev.get("user_facts"):
        if prev.get("delivery_city"):
            user_facts.setdefault("city", prev["delivery_city"])
        if prev.get("budget_paise") is not None:
            user_facts.setdefault("budget_inr",
                                  int(round(prev["budget_paise"] / 100)))
        if prev.get("budget_any"):
            user_facts.setdefault("budget_inr", None)
        if prev.get("max_eta_days") is not None:
            user_facts.setdefault("deadline_days", prev["max_eta_days"])
        if prev.get("zero_power"):
            user_facts.setdefault("rx_mode", "ZERO_POWER")
        elif prev.get("rx"):
            user_facts.setdefault("rx_mode", "PRESCRIPTION")
            user_facts.setdefault("rx_values", prev["rx"])
    for legacy, canon in _LEGACY_FILTER_MAP.items():
        if canon not in filters and prev.get(legacy) not in (None, [], {}, ""):
            filters[canon] = copy.deepcopy(prev[legacy])
    return user_facts, filters


def reduce_state(prev_state: Optional[dict], plan: TurnPlan,
                 mirror_context: Optional[dict] = None) -> dict:
    """Pure reducer: returns a new state keeping durable facts and ephemeral
    search filters in separate namespaces (legacy flat keys stay in sync)."""
    state = copy.deepcopy(prev_state or {})
    user_facts, filters = _normalise_legacy(state)

    ctx = mirror_context or state.get("mirror_context") or {}
    if isinstance(ctx, dict):
        if ctx.get("selected_sku") and (
                not user_facts.get("selected_sku")
                or state.get("selected_sku_source") == "mirror"):
            user_facts["selected_sku"] = ctx["selected_sku"]
        if ctx.get("appearance") and not user_facts.get("appearance"):
            user_facts["appearance"] = ctx["appearance"]

    for k, v in plan.user_patch.items():
        if k in _USER_FACT_KEYS and v is not None:
            user_facts[k] = v
    if plan.user_patch.get("deadline_days") is not None:
        user_facts.pop("delivery_flexible", None)
    if user_facts.get("delivery_flexible"):
        user_facts.pop("deadline_days", None)

    def _drop_values(current: dict, rv: dict):
        for k, vals in (rv or {}).items():
            if k not in current:
                continue
            want = {str(v).strip().lower() for v in vals or []}
            cur = current[k]
            if isinstance(cur, list):
                left = [x for x in cur if str(x).strip().lower() not in want]
                if left:
                    current[k] = left
                else:
                    current.pop(k, None)
            elif str(cur).strip().lower() in want:
                current.pop(k, None)

    def _drop_keys(current: dict, keys):
        for k in keys or []:
            current.pop(k, None)

    facet_keys = set(_FACET_LEGACY.values())
    ont_facet_keys = set(_FACET_ONTOLOGY.values())
    facets = facets_from_filters(filters)
    other = {k: copy.deepcopy(v) for k, v in filters.items()
             if k not in facet_keys and k != "facets"}
    if isinstance(other.get("ontology"), dict):
        ont_rest = {k: v for k, v in other["ontology"].items()
                    if k not in ont_facet_keys}
        if ont_rest:
            other["ontology"] = ont_rest
        else:
            other.pop("ontology", None)
    patch_ont = plan.search_patch.get("ontology")
    patch_functional = (patch_ont.get("functional_nodes")
                        if isinstance(patch_ont, dict) else None)
    other_patch = {}
    for k, v in plan.search_patch.items():
        if k in _FACET_LEGACY_TO_FACET or k == "ontology":
            continue
        if k in _SEARCH_FILTER_KEYS and v not in (None, [], {}):
            other_patch[k] = copy.deepcopy(v)
    other_remove = [k for k in (plan.remove_filters or [])
                    if k not in _FACET_LEGACY_TO_FACET]
    other_remove_values = {k: v for k, v in (plan.remove_values or {}).items()
                           if k not in _FACET_LEGACY_TO_FACET
                           and k not in _FACET_ONTOLOGY_TO_FACET}

    def _set_functional(target: dict):
        if patch_functional:
            target["ontology"] = dict(target.get("ontology") or {},
                                      functional_nodes=copy.deepcopy(patch_functional))

    if plan.scope_op == "REPLACE_SEARCH":
        old = other
        other = {k: old[k] for k in plan.explicit_keeps if k in old}
        _drop_keys(other, other_remove)
        for k, v in other_patch.items():
            other[k] = copy.deepcopy(v)
        if "ontology" not in other_remove:
            _set_functional(other)
        _drop_values(other, other_remove_values)
    elif plan.scope_op == "NARROW_SEARCH":
        if "ontology" in other_remove and isinstance(other.get("ontology"), dict):
            ont_rest = {k: v for k, v in other["ontology"].items()
                        if k != "functional_nodes"}
            if ont_rest:
                other["ontology"] = ont_rest
            else:
                other.pop("ontology", None)
        _drop_keys(other, [k for k in other_remove if k != "ontology"])
        _drop_values(other, other_remove_values)
        for k, v in other_patch.items():
            other[k] = copy.deepcopy(v)
        if "ontology" not in other_remove:
            _set_functional(other)
    elif plan.scope_op == "CLEAR_FILTER":
        if plan.remove_filters or plan.remove_values:
            _drop_keys(other, other_remove)
            _drop_values(other, other_remove_values)
        elif plan.search_patch:
            for k in other_patch:
                other.pop(k, None)
            if "ontology" in plan.search_patch:
                other.pop("ontology", None)
        else:
            other = {}

    ops = plan.facet_ops or build_facet_ops(
        plan.search_patch, plan.remove_filters, plan.remove_values,
        plan.explicit_keeps, plan.scope_op)
    facets = _apply_facet_ops(facets, ops)
    filters = sync_facets(other, facets)

    state["user_facts"] = user_facts
    state["search_filters"] = filters

    # Keep the legacy flat keys downstream code reads in sync; stale search
    # keys must disappear when a REPLACE_SEARCH clears them.
    for canon in _SEARCH_FILTER_KEYS:
        legacy = _FILTER_TO_LEGACY.get(canon)
        if legacy is None:
            continue
        if canon in filters and filters[canon] not in (None, [], {}):
            state[legacy] = copy.deepcopy(filters[canon])
        else:
            state.pop(legacy, None)
    state.pop("dna_delta", None)
    if not (filters.get("facets") or {}).get("occasions") and state.get("use_case") in (
            "party", "office", "sports", "reading"):
        state.pop("use_case", None)

    if "pincode" in user_facts:
        state["pincode"] = user_facts["pincode"]
    if "city" in user_facts:
        state["delivery_city"] = user_facts["city"]
    if "budget_inr" in user_facts and user_facts["budget_inr"] is not None:
        state["budget_paise"] = int(user_facts["budget_inr"]) * 100
        state["budget_inr"] = int(user_facts["budget_inr"])
    if user_facts.get("delivery_flexible"):
        state["delivery_flexible"] = True
        state.pop("max_eta_days", None)
        state.pop("deadline_iso", None)
    elif "deadline_days" in user_facts:
        state["max_eta_days"] = user_facts["deadline_days"]
        if state.get("delivery_flexible"):
            state["delivery_flexible"] = False
    if "rx_mode" in user_facts:
        if user_facts["rx_mode"] == "ZERO_POWER":
            state["zero_power"] = True
        elif user_facts["rx_mode"] == "PRESCRIPTION" and not state.get("rx"):
            if user_facts.get("rx_values"):
                state["rx"] = copy.deepcopy(user_facts["rx_values"])
    if "rx_values" in user_facts and user_facts["rx_values"]:
        state["rx"] = copy.deepcopy(user_facts["rx_values"])
    if "selected_sku" in user_facts:
        state["selected_sku"] = user_facts["selected_sku"]
    return state
