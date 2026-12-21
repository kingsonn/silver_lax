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
              "CANCEL", "CLARIFY", "CHITCHAT"]
ScopeOp = Literal["REPLACE_SEARCH", "NARROW_SEARCH", "CLEAR_FILTER", "NONE"]
FactTarget = Literal["delivery_eta", "stock", "price_quote", "rx_compat",
                     "offers"]


class TurnPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    act: Act = "CHITCHAT"
    scope_op: ScopeOp = "NONE"
    fact_target: Optional[FactTarget] = None
    search_patch: dict[str, Any] = Field(default_factory=dict)
    user_patch: dict[str, Any] = Field(default_factory=dict)
    explicit_keeps: list[str] = Field(default_factory=list)
    occasion_nodes: list[str] = Field(default_factory=list)
    vibe_nodes: list[str] = Field(default_factory=list)
    functional_nodes: list[str] = Field(default_factory=list)
    explicit_avoids: list[str] = Field(default_factory=list)
    frame_shape: list[str] = Field(default_factory=list)
    frame_color: list[str] = Field(default_factory=list)
    frame_material: list[str] = Field(default_factory=list)
    rim_type: list[str] = Field(default_factory=list)
    continuous_targets: dict[str, Any] = Field(default_factory=dict)
    reply_summary: Optional[str] = None


_SEARCH_FILTER_KEYS = ("frame_shape", "frame_color", "frame_material",
                       "frame_size", "frame_type", "style_deltas", "gender",
                       "ontology", "continuous_targets", "explicit_avoids")
_USER_FACT_KEYS = ("pincode", "city", "rx_mode", "rx_values", "budget_inr",
                   "deadline_days", "appearance", "selected_sku")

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
    functional_nodes = _merged("functional_nodes")
    explicit_avoids = _merged("explicit_avoids")
    frame_shape = [s for s in (style_graph.canonical_shape(x, vocab)
                               for x in _merged("frame_shape")) if s]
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
    if functional_nodes:
        ontology["functional_nodes"] = functional_nodes
    if ontology:
        search_patch["ontology"] = ontology
    if explicit_avoids:
        search_patch["explicit_avoids"] = explicit_avoids
    if continuous:
        search_patch["continuous_targets"] = continuous
    has_semantic = bool(ontology or explicit_avoids or continuous)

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
        functional_nodes=functional_nodes, explicit_avoids=explicit_avoids,
        frame_shape=frame_shape, frame_color=frame_color,
        frame_material=frame_material, rim_type=rim_type,
        continuous_targets=continuous, reply_summary=reply_summary,
    )

    def make(act: str, scope_op: str, fact_target: Optional[str] = None):
        patch = search_patch if act in ("BROWSE", "REFINE_DELTA", "ORDER") else {}
        return TurnPlan(act=act, scope_op=scope_op, fact_target=fact_target,
                        search_patch=copy.deepcopy(patch),
                        user_patch=user_patch, explicit_keeps=keeps, **plan_kw)

    if _CANCEL_RE.search(q):
        return make("CANCEL", "CLEAR_FILTER")
    if slots.get("affirmative") and (
            state.get("awaiting") == "confirm" or state.get("basket")):
        return make("CONFIRM", "NONE")
    if _CLEAR_RE.search(q):
        return make("BROWSE", "CLEAR_FILTER")

    # CHECK_FACT: one precise fact, never an order.
    delivery_q = bool(_DELIVERY_Q_RE.search(msg))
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
                and not _REPLACE_RE.search(q)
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
        if llm_act in ("BROWSE", "REFINE_DELTA"):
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
        llm_scope = (llm or {}).get("scope_op")
        if act == "REFINE_DELTA":
            scope = "NARROW_SEARCH"
        elif llm_scope == "CLEAR_FILTER":
            scope = "CLEAR_FILTER"
        else:
            scope = "REPLACE_SEARCH"
        return make(act, scope)

    if slots.get("greeting"):
        return make("CHITCHAT", "NONE")
    return make("CHITCHAT", "NONE")


def _normalise_legacy(prev: dict):
    user_facts = dict(prev.get("user_facts") or {})
    filters = dict(prev.get("search_filters") or {})
    if not prev.get("user_facts"):
        for k in ("pincode", "selected_sku", "appearance"):
            if prev.get(k) not in (None, "", {}):
                user_facts.setdefault(k, prev[k])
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

    if plan.scope_op == "REPLACE_SEARCH":
        old = dict(filters)
        filters = {k: old[k] for k in plan.explicit_keeps if k in old}
        for k, v in plan.search_patch.items():
            if v not in (None, [], {}):
                filters[k] = copy.deepcopy(v)
    elif plan.scope_op == "NARROW_SEARCH":
        for k, v in plan.search_patch.items():
            if v not in (None, [], {}):
                filters[k] = copy.deepcopy(v)
    elif plan.scope_op == "CLEAR_FILTER":
        if plan.search_patch:
            for k in plan.search_patch:
                filters.pop(k, None)
        else:
            filters = {}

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

    if "pincode" in user_facts:
        state["pincode"] = user_facts["pincode"]
    if "city" in user_facts:
        state["delivery_city"] = user_facts["city"]
    if "budget_inr" in user_facts and user_facts["budget_inr"] is not None:
        state["budget_paise"] = int(user_facts["budget_inr"]) * 100
        state["budget_inr"] = int(user_facts["budget_inr"])
    if "deadline_days" in user_facts:
        state.setdefault("max_eta_days", user_facts["deadline_days"])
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
