"""Multi-turn orchestrator for SureCart agent.

Per turn: security scan → deterministic intent (LLM only when ambiguous)
→ slot memory in sessions.state → skills (filter, price, Rx, stock/ETA)
→ guard → confirm gate → SQL commit with idempotency + recovery.
Never writes to carts without explicit user confirmation, and every
failure returns an actionable card instead of a raw error.
"""
import copy
import hashlib
import json
import os
import re
import time
from datetime import date, timedelta

import app.cart as cart
import app.db as db
import app.guard as guard
import app.intent as intent
import app.models as models
import app.skills as skills
import app.style_graph as style_graph
from app.skills import Trace


def fmt_inr(paise):
    if paise is None:
        return "₹0"
    return "₹{:,.0f}".format(paise / 100)


def _lens_label(lens_type, rules):
    row = rules["lens_addons"].get(lens_type)
    return row["label"] if row else lens_type


def _mk_key(session_id, items, total, use_gold):
    basis = json.dumps([sorted(i.items()) for i in items], sort_keys=True) + \
        f"|{total}|{use_gold}|{session_id}"
    return "cart-" + hashlib.md5(basis.encode()).hexdigest()[:20]


_STOCK_SQL = ("select sku_id, coalesce(sum(atp_qty),0)::int as atp "
              "from sku_stock group by sku_id")


def _stock_snapshot(pincode=None):
    """Per-SKU ATP: zone-store scoped when a serviceable PIN is known,
    otherwise global ATP."""
    try:
        return skills.stock_snapshot(pincode)
    except Exception:
        rows = db.query(_STOCK_SQL)
        return {r["sku_id"]: r["atp"] for r in rows}


def _session_owner():
    """Eval runs tag their rows so a reset only clears eval-owned state."""
    return "eval" if os.environ.get("EVAL_SCOPE") == "1" else "ui"


def _get_session(session_id=None):
    if session_id:
        rows = db.pipeline([
            ("select session_id::text as sid, customer_id, state from sessions "
             "where session_id::text = %s", [session_id], False),
            (_STOCK_SQL, None, False),
        ])
        hit = rows[0]
        if hit:
            row = hit[0]
            state = row.get("state") or {}
            state.setdefault("history", [])
            return (row["sid"], row["customer_id"], state,
                    {r["sku_id"]: r["atp"] for r in rows[1]})
    rows = db.pipeline([
        ("insert into sessions (user_ref) values (%s) "
         "returning session_id::text as sid", [_session_owner()], False),
        (_STOCK_SQL, None, False),
    ])
    new_id = rows[0][0]["sid"]
    return (new_id, None, {"history": []},
            {r["sku_id"]: r["atp"] for r in rows[1]})


def _bind_customer(state, customer_id):
    """Bind a known profile, or treat any unknown/empty id as a guest.

    Guests get no saved size, no saved prescription and no Gold status; every
    parameter has to come from the conversation. Switching from a profile to
    guest clears anything that came from the saved profile.
    """
    cid = (customer_id or "").strip() if isinstance(customer_id, str) else ""
    if cid and cid == state.get("customer_id"):
        return
    cust = skills.load_customers().get(cid) if cid else None
    if not cust:
        prev_was_profile = bool(state.get("customer_id"))
        state["customer_id"] = None
        state["customer_name"] = "Guest"
        state["is_guest"] = True
        if prev_was_profile:
            state["has_active_gold"] = False
            state.pop("saved_rx", None)
            state.pop("saved_rx_id", None)
            if state.get("rx_mode") == "saved_rx":
                state.pop("rx_mode", None)
            if state.get("frame_size") and state.get("frame_size") == state.get(
                    "saved_size"):
                state.pop("frame_size", None)
            state.pop("saved_size", None)
        else:
            state.setdefault("has_active_gold", False)
        return
    state["customer_id"] = cid
    state["is_guest"] = False
    state["customer_name"] = cust["display_name"]
    state["has_active_gold"] = bool(cust["has_active_gold"])
    if cust.get("saved_size") and not state.get("frame_size"):
        state["frame_size"] = cust["saved_size"]
        state["saved_size"] = cust["saved_size"]
    if cust.get("saved_rx"):
        state["saved_rx"] = cust["saved_rx"]
        state["saved_rx_id"] = cust.get("saved_rx_id") or "RX_ON_FILE"
        state.setdefault("rx_mode", "saved_rx")


def _persist(session_id, state, trace_rows=None):
    """Write session state under a row lock, folding in any Mirror context
    that arrived from a concurrent PATCH while this turn was being computed."""
    with db.pool().connection() as c:
        with c.transaction():
            row = c.execute(
                "select state from sessions where session_id::text = %s for update",
                [session_id]).fetchone()
            if row:
                ctx = (row[0] or {}).get("mirror_context")
                if isinstance(ctx, dict) and ctx:
                    _apply_context(state, ctx)
            c.execute("update sessions set state = %s, updated_at = now() "
                      "where session_id::text = %s",
                      [json.dumps(state, default=str), session_id])
            if trace_rows:
                with c.cursor() as cur:
                    cur.executemany(skills.TRACE_INSERT, trace_rows)


_APPEARANCE_ALIASES = {
    "face_shape": ("face_shape", "faceShape", "face"),
    "complexion": ("complexion", "skin_tone", "skinTone", "skin_depth"),
    "frame_size": ("frame_size", "frameSize", "size"),
}
_RX_ALIASES = {
    "od_sph": ("od_sph", "right_sph", "sph_r", "r_sph", "sph_right"),
    "os_sph": ("os_sph", "left_sph", "sph_l", "l_sph", "sph_left"),
    "od_cyl": ("od_cyl", "right_cyl", "cyl_r", "r_cyl", "cyl_right"),
    "os_cyl": ("os_cyl", "left_cyl", "cyl_l", "l_cyl", "cyl_left"),
    "od_axis": ("od_axis", "right_axis", "axis_r", "r_axis", "axis_right"),
    "os_axis": ("os_axis", "left_axis", "axis_l", "l_axis", "axis_left"),
    "pd_mm": ("pd_mm", "pd", "pupillary_distance", "pd_mm_val"),
}


def _normalize_mirror_rx(raw):
    if not isinstance(raw, dict):
        return None
    src = {}
    for side, prefix in (("right", "od"), ("left", "os")):
        nested = raw.get(side)
        if isinstance(nested, dict):
            for k, v in nested.items():
                src.setdefault(f"{prefix}_{k}", v)
    for side, prefix in (("od", "od"), ("os", "os")):
        nested = raw.get(side)
        if isinstance(nested, dict):
            for k, v in nested.items():
                src.setdefault(f"{prefix}_{k}", v)
    src.update(raw)
    out = {}
    for target, names in _RX_ALIASES.items():
        for name in names:
            val = src.get(name)
            if val is None or val == "":
                continue
            try:
                num = float(str(val).replace("+", "").strip())
            except (TypeError, ValueError):
                continue
            if target in ("od_sph", "os_sph") and abs(num) > 20:
                continue
            if target in ("od_cyl", "os_cyl") and abs(num) > 10:
                continue
            if target in ("od_axis", "os_axis") and not (0 <= num <= 180):
                continue
            if target == "pd_mm" and not (25 <= num <= 80):
                continue
            out[target] = round(num, 2)
            break
    if out.get("od_sph") is None and out.get("os_sph") is None:
        return None
    return out


def _apply_context(state, context, *, persist=False):
    """Seed session state from Mirror context unless chat already overrode it."""
    if not isinstance(context, dict):
        return state
    explicit = set(state.get("explicit_fields") or [])
    stored = state.get("mirror_context")
    if not isinstance(stored, dict):
        stored = {}
    prev_mirror_sku = str(stored["selected_sku"]) if stored.get("selected_sku") else None
    incoming_sku = context.get("selected_sku")
    for key in ("selected_sku", "appearance", "mirror_rx", "pincode"):
        if context.get(key) is not None:
            stored[key] = context[key]
    if context:
        state["mirror_context"] = stored
    ctx_pin = stored.get("pincode")
    if ctx_pin and "pincode" not in explicit and _pin_ok(ctx_pin):
        if state.get("pincode") != ctx_pin:
            state["pincode"] = ctx_pin
            state["pincode_source"] = "mirror"
    sku = stored.get("selected_sku")
    if sku:
        sku = str(sku)
        mirror_changed = incoming_sku is not None and sku != prev_mirror_sku
        source = state.get("selected_sku_source")
        if (mirror_changed or "selected_sku" not in explicit
                or not state.get("selected_sku") or source == "mirror"):
            if state.get("selected_sku") != sku:
                state["selected_sku"] = sku
                state["selected_sku_source"] = "mirror"
    appearance = stored.get("appearance")
    if isinstance(appearance, dict):
        state["appearance"] = dict(appearance)
        for field, names in _APPEARANCE_ALIASES.items():
            if field in explicit:
                continue
            val = next((appearance.get(n) for n in names
                        if appearance.get(n) not in (None, "")), None)
            if val is None:
                continue
            text = str(val).strip()
            if field == "frame_size":
                low = text.lower()
                if low in ("narrow", "small", "slim"):
                    text = "Narrow"
                elif low in ("wide", "large", "big"):
                    text = "Wide"
                elif low in ("medium", "regular", "average"):
                    text = "Medium"
                else:
                    continue
            else:
                text = text.title()
            state[field] = text
            state["context_seeded_fields"] = list(dict.fromkeys(
                (state.get("context_seeded_fields") or []) + [field]))
    if not (explicit & {"rx", "rx_mode", "zero_power", "prescription_lens"}):
        rx = _normalize_mirror_rx(stored.get("mirror_rx"))
        if rx:
            state["rx"] = rx
            state["rx_mode"] = "new_rx"
            state["zero_power"] = False
            state["prescription_lens"] = True
            if state.get("is_guest"):
                state.pop("saved_rx", None)
            state["rx_source"] = "mirror"
    return state


def _usage_out(usage):
    """Session cost summary shared by chat replies, voice events and the usage API."""
    llm_cost = int(usage.get("llm_cost_paise") or 0)
    voice_cost = int(round(float(usage.get("voice_cost_paise") or 0)))
    return {
        "llm_calls": int(usage.get("llm_calls") or 0),
        "llm_cost_paise": llm_cost,
        "voice_cost_paise": voice_cost,
        "voice_requests": int(usage.get("voice_requests") or 0),
        "total_cost_paise": llm_cost + voice_cost,
    }


def add_voice_usage(session_id, cost_paise, requests=1):
    """Add one voice turn's Sarvam STT+TTS cost to the session usage totals."""
    if not session_id:
        return None
    try:
        row = db.one("select session_id::text as sid, state from sessions "
                     "where session_id::text = %s", [session_id])
        if not row:
            return None
        state = row.get("state") or {}
        usage = dict(state.get("usage") or {})
        usage["voice_cost_paise"] = float(usage.get("voice_cost_paise") or 0) + float(cost_paise or 0)
        usage["voice_requests"] = int(usage.get("voice_requests") or 0) + int(requests)
        state["usage"] = usage
        _persist(row["sid"], state)
        out = _usage_out(usage)
        out["session_id"] = row["sid"]
        return out
    except Exception:
        return None


def session_usage(session_id):
    """Session totals for the cost footer: LLM + voice cost and LLM call count."""
    try:
        row = db.one("select session_id::text as sid, state from sessions "
                     "where session_id::text = %s", [session_id])
    except Exception:
        return None
    if not row:
        return None
    state = row.get("state") or {}
    usage = state.get("usage")
    if not usage:
        try:
            agg = db.one(
                "select coalesce(sum(cost_paise),0)::int as cost_paise, "
                "coalesce(sum(llm_calls),0)::int as llm_calls, "
                "coalesce(sum(case when tool = 'voice_sarvam' then cost_paise else 0 end),0)::int as voice_cost, "
                "coalesce(sum(case when tool = 'voice_sarvam' then 1 else 0 end),0)::int as voice_requests "
                "from trace_logs where session_id::text = %s", [session_id]) or {}
        except Exception:
            agg = {}
        voice_cost = int(agg.get("voice_cost") or 0)
        usage = {
            "llm_calls": int(agg.get("llm_calls") or 0),
            "llm_cost_paise": max(0, int(agg.get("cost_paise") or 0) - voice_cost),
            "voice_cost_paise": voice_cost,
            "voice_requests": int(agg.get("voice_requests") or 0),
        }
    out = _usage_out(usage)
    out["session_id"] = row["sid"]
    return out


def update_session_context(session_id, context):
    """PATCH /api/sessions/{id}/context: persist Mirror context into state."""
    try:
        with db.pool().connection() as c:
            with c.transaction():
                row = c.execute(
                    "insert into sessions (session_id, user_ref, state) "
                    "values (%s::uuid, %s, %s::jsonb) "
                    "on conflict (session_id) do update set user_ref = sessions.user_ref "
                    "returning session_id::text as sid, state",
                    [session_id, _session_owner(),
                     json.dumps({"history": []})]).fetchone()
                if not row:
                    return None
                sid, raw_state = row
                state = raw_state or {}
                state.setdefault("history", [])
                _apply_context(state, context)
                c.execute("update sessions set state = %s, updated_at = now() "
                          "where session_id::text = %s",
                          [json.dumps(state, default=str), sid])
    except Exception:
        return None
    return {
        "session_id": sid,
        "context": state.get("mirror_context") or {},
        "seeded": {k: state.get(k) for k in (
            "selected_sku", "face_shape", "complexion", "frame_size",
            "rx", "rx_mode") if state.get(k) is not None},
    }


def _active_constraints(state):
    keys = ("pincode", "frame_size", "frame_type", "shapes", "colors",
            "budget_paise", "budget_any", "deadline_iso", "delivery_flexible",
            "face_shape", "complexion", "use_case", "rx_mode", "zero_power",
            "blue_cut", "material", "lens_type", "selected_sku")
    out = {k: state.get(k) for k in keys
           if state.get(k) not in (None, False, [], "")}
    sf = state.get("search_filters") or {}
    facets = sf.get("facets") if isinstance(sf.get("facets"), dict) else {}
    for k in ("occasions", "vibes", "archetypes", "avoids"):
        if facets.get(k):
            out[k] = list(facets[k])
    if isinstance(sf.get("ontology"), dict) and sf["ontology"]:
        out["ontology"] = sf["ontology"]
    rx = state.get("rx")
    if isinstance(rx, dict) and rx.get("od_sph") is not None and rx.get("os_sph") is not None:
        def _eye(side):
            text = f"{rx[f'{side}_sph']:+.2f}"
            cyl = rx.get(f"{side}_cyl")
            if cyl:
                text += f"/{cyl:+.2f}"
                if rx.get(f"{side}_axis") is not None:
                    text += f"×{int(rx[f'{side}_axis'])}"
            return text
        parts = [f"R {_eye('od')}", f"L {_eye('os')}"]
        if rx.get("pd_mm") is not None:
            parts.append(f"PD {rx['pd_mm']:g}")
        out["rx"] = " · ".join(parts)
    return out


def _reason_field(reason):
    r = str(reason or "").lower()
    if r.startswith(("budget", "over_budget")):
        return "budget_paise"
    if r.startswith(("eta", "deadline")):
        return "deadline_iso"
    if r.startswith("pin"):
        return "pincode"
    if r.startswith("cod") or "payment" in r:
        return "payment_status"
    if r.startswith("gold"):
        return "gold_choice"
    if r.startswith("stock"):
        return "stock"
    if r.startswith("price"):
        return "price"
    if "rx" in r or "prescription" in r:
        return "rx"
    return None


def _suggested_sku(card, state):
    if isinstance(card, dict):
        if card.get("suggested_sku_id"):
            return card["suggested_sku_id"]
        for key in ("options", "items", "alternatives"):
            for item in card.get(key) or []:
                if isinstance(item, dict) and item.get("sku_id"):
                    return item["sku_id"]
        earliest = card.get("earliest_option")
        if isinstance(earliest, dict) and earliest.get("sku_id"):
            return earliest["sku_id"]
    for b in state.get("basket") or []:
        if b.get("sku_id"):
            return b["sku_id"]
    return state.get("selected_sku")


def _lens_for(state, wearer=None):
    if wearer and wearer.get("lens_type"):
        lt = wearer["lens_type"]
        if lt in ("SINGLE_VISION", "BIFOCAL", "PROGRESSIVE") and state.get("blue_cut"):
            return f"{lt}_BLUE_CUT"
        return lt
    other = state.get("other_lens")
    if isinstance(other, str) and other and not state.get("blue_cut"):
        return other
    has_rx = bool(state.get("rx")) or state.get("rx_mode") in ("new_rx", "saved_rx") \
        or bool(state.get("prescription_lens"))
    if has_rx:
        raw_base = state.get("prescription_lens")
        base = raw_base.upper() if isinstance(raw_base, str) else ""
        if base not in ("SINGLE_VISION", "BIFOCAL", "PROGRESSIVE"):
            base = "SINGLE_VISION"
        return "SINGLE_VISION_BLUE_CUT" if (state.get("blue_cut")
                                            and base == "SINGLE_VISION") else base
    return "BLUE_CUT" if state.get("blue_cut") else "ZERO_POWER"


def _rx_for(state, wearer=None):
    if wearer and wearer.get("rx_mode") == "saved_rx":
        if wearer.get("id") == "PRIMARY" and state.get("saved_rx"):
            return state["saved_rx"]
        return "ON_FILE"
    if wearer is not None and wearer.get("id") != "PRIMARY":
        return state.get("rx")
    if state.get("rx"):
        return state["rx"]
    if state.get("rx_mode") == "saved_rx":
        return state.get("saved_rx") or "ON_FILE"
    return None


def _rx_format_issues(state):
    """Ask again when a prescription is incomplete; report missing lens range."""
    rx_mode = state.get("rx_mode")
    rx = state.get("rx")
    if rx_mode == "saved_rx" and not state.get("saved_rx"):
        return [("saved_rx", "prescription values — you're shopping as a guest with "
                 "no saved prescription, so share R/L SPH, CYL/AXIS (if written) and PD")]
    if rx_mode == "saved_rx" and state.get("saved_rx"):
        return []
    if rx_mode != "new_rx" and not rx:
        return []
    fmt = ("R SPH -2.00 CYL -0.50 AXIS 90, L SPH -2.25 CYL -0.25 AXIS 180, PD 63")
    form = f"share it as {fmt}, or fill in the prescription form below"
    if not isinstance(rx, dict) or all(
            rx.get(k) is None for k in
            ("od_sph", "os_sph", "od_cyl", "os_cyl", "pd_mm")):
        return [("prescription_format", f"your prescription — {form}")]
    missing_eyes = []
    for side, label in (("od", "right"), ("os", "left")):
        if rx.get(f"{side}_sph") is None:
            missing_eyes.append(label)
    if missing_eyes:
        return [("prescription_format",
                 f"SPH for your {' and '.join(missing_eyes)} eye — add it to your "
                 f"prescription ({form})")]
    axis_missing = []
    for side, label in (("od", "right"), ("os", "left")):
        cyl = rx.get(f"{side}_cyl")
        if cyl is not None and abs(cyl) > 0 and rx.get(f"{side}_axis") is None:
            axis_missing.append(label)
    if axis_missing:
        return [("prescription_format",
                 f"AXIS for your {' and '.join(axis_missing)} eye (CYL needs an AXIS "
                 f"between 1 and 180, e.g. AXIS 90; {form})")]
    bad_axis = [s for s in ("od", "os")
                if rx.get(f"{s}_axis") is not None
                and not (0 <= rx[f"{s}_axis"] <= 180)]
    if bad_axis:
        return [("prescription_format",
                 "an AXIS value between 1 and 180 for each eye with CYL")]
    if rx.get("pd_mm") is None:
        return [("prescription_format",
                 f"PD (pupillary distance in mm, e.g. PD 63) — {form}")]
    if not (25 <= rx["pd_mm"] <= 80):
        return [("prescription_format", "PD between 25 and 80 mm")]
    if any(abs(rx.get(k) or 0) > 8.0 for k in ("od_sph", "os_sph")):
        return [("lens_unavailable",
                 "such high-power lenses (SPH above ±8.00) are not present in our "
                 "lens range")]
    if any(abs(rx.get(k) or 0) > 4.0 for k in ("od_cyl", "os_cyl")):
        return [("lens_unavailable",
                 "such high-cylinder lenses (CYL above ±4.00) are not present in our "
                 "lens range")]
    return []


def _missing_fields(state):
    missing = []
    if not state.get("pincode"):
        missing.append(("pincode", "your 6-digit delivery PIN code"))
    if state.get("basket_from_cart"):
        if not state.get("deadline_iso") and state.get("max_eta_days") is None \
                and not state.get("delivery_flexible"):
            missing.append(("delivery", "when you need delivery by (e.g. 'by "
                             "Friday', 'tomorrow', or 'anytime')"))
        return missing
    if not state.get("frame_size"):
        missing.append(("frame_size", "frame size — Narrow, Medium or Wide"))
    if not any(state.get(k) for k in (
            "rx_mode", "rx", "zero_power", "blue_cut", "other_lens",
            "prescription_lens")):
        missing.append(("lens_mode", "lens type — zero power, blue-cut, single "
                         "vision, bifocal or progressive (or share a prescription)"))
    else:
        missing.extend(_rx_format_issues(state))
    if not any(state.get(k) for k in ("frame_type", "shapes", "_product_frame_type")):
        missing.append(("frame_type", "frame type — Full Rim, Half Rim or Rimless "
                         "(or a shape like rectangle/round)"))
    if not state.get("deadline_iso") and state.get("max_eta_days") is None \
            and not state.get("delivery_flexible"):
        missing.append(("delivery", "when you need delivery by (e.g. 'by Friday', "
                         "'tomorrow', or 'anytime')"))
    return missing


def _style_missing(state, count):
    missing = []
    if count > 12 and not state.get("face_shape"):
        missing.append(("face_shape", "your face shape — Oval, Round, Square, "
                         "Heart, Diamond or Oblong"))
    if count > 12 and not state.get("complexion"):
        missing.append(("complexion", "your complexion — Fair, Medium, Wheatish "
                         "or Dusky"))
    return missing


_MISSING_LABELS = {
    "pincode": "delivery PIN",
    "frame_size": "frame size",
    "lens_mode": "lens type / prescription",
    "rx": "prescription",
    "prescription_format": "prescription format",
    "saved_rx": "prescription",
    "frame_type": "frame type",
    "budget": "budget",
    "delivery": "delivery date",
    "face_shape": "face shape",
    "complexion": "complexion",
    "lens_unavailable": "lens range",
}


_MISSING_CHIPS = {
    "pincode": [{"label": "Use Mirror PIN", "action": "use_session_pin"}],
    "frame_size": [{"label": "Narrow", "text": "Narrow frame size"},
                   {"label": "Medium", "text": "Medium frame size"},
                   {"label": "Wide", "text": "Wide frame size"}],
    "lens_mode": [{"label": "Zero power · blue-cut", "text": "Zero power, blue-cut lenses"},
                  {"label": "I have a prescription", "text": "I have a prescription"}],
    "frame_type": [{"label": "Full Rim", "text": "Full Rim"},
                   {"label": "Half Rim", "text": "Half Rim"},
                   {"label": "Rimless", "text": "Rimless"}],
    "budget": [{"label": "Under ₹2,000", "text": "budget under ₹2,000"},
               {"label": "Under ₹3,500", "text": "budget under ₹3,500"},
               {"label": "Flexible", "text": "no budget limit"}],
    "delivery": [{"label": "Today", "text": "deliver today"},
                 {"label": "Tomorrow", "text": "deliver tomorrow"},
                 {"label": "This weekend", "text": "deliver this weekend"}],
    "face_shape": [{"label": "Oval", "text": "Oval face"},
                   {"label": "Round", "text": "Round face"},
                   {"label": "Square", "text": "Square face"}],
    "complexion": [{"label": "Fair", "text": "Fair complexion"},
                   {"label": "Medium", "text": "Medium complexion"},
                   {"label": "Wheatish", "text": "Wheatish complexion"},
                   {"label": "Dusky", "text": "Dusky complexion"}],
}


def _batch_fields(missing):
    fields = []
    for key, hint in missing:
        kind = "pincode" if key == "pincode" else (
            "rx" if key in ("rx", "prescription_format", "saved_rx") else "choice")
        fields.append({
            "key": key,
            "label": _MISSING_LABELS.get(key, key),
            "hint": hint,
            "kind": kind,
            "chips": _MISSING_CHIPS.get(key, []),
        })
    return fields


def _clarify_card(missing, state, intro=None):
    first_key, first_h = missing[0]
    if len(missing) == 1:
        if intro:
            q = f"{intro}, please send {first_h}."
        else:
            q = (f"To continue — I still need {first_h}. "
                 "Then I'll check stock, price and delivery for your frames and lenses.")
    else:
        labels = [_MISSING_LABELS.get(k, k) for k, _ in missing]
        lead = f"{intro}, I still need: " if intro else "Quick details needed: "
        q = (f"{lead}{', '.join(labels[:-1])} and {labels[-1]}. Send them "
             "together in one message or fill the fields below — I'll check "
             "stock, price and delivery as soon as they're in.")
    locked = {k: state.get(k) for k in
              ("budget_paise", "budget_any", "frame_size", "pincode",
               "use_case", "shapes", "colors", "deadline_iso",
               "delivery_flexible", "frame_type", "face_shape", "complexion")
              if state.get(k) not in (None, False)}
    return {
        "type": "clarify",
        "question": q,
        "missing": [k for k, _ in missing],
        "ask": first_key,
        "failing_field": first_key,
        "fields": _batch_fields(missing),
        "locked": locked,
    }


def _offers_card(state, trace):
    data = skills.active_offers(trace)
    gold_offers = [o for o in data["offers"] if o["gold_required"]]
    open_offers = [o for o in data["offers"] if not o["gold_required"]]
    parts = []
    if open_offers:
        parts.append("Everyone: " + "; ".join(o["title"] for o in open_offers))
    if gold_offers:
        parts.append(
            f"Gold members ({fmt_inr(data['gold_fee_paise'])} one-time membership): "
            + "; ".join(o["title"] for o in gold_offers))
    parts.append(f"COD available up to {fmt_inr(data['cod_max_paise'])}.")
    return {
        "type": "offers",
        "question": "Here are the offers active right now from our live offers table: "
                    + " | ".join(parts),
        "offers": data["offers"],
        "gold_fee_paise": data["gold_fee_paise"],
        "gold_fee_label": fmt_inr(data["gold_fee_paise"]),
        "cod_max_paise": data["cod_max_paise"],
        "cod_max_label": fmt_inr(data["cod_max_paise"]),
        "offers_count": data["rows"],
    }


def _unsupported_lens_card(label):
    avail = ", ".join(o["label"] for o in skills.lens_options())
    return {
        "type": "no_match",
        "reason": "lens_unavailable",
        "question": (f"We don't have {label} in stock — that lens type isn't in our "
                     f"catalogue. Available lens types: {avail}. Pick one of these "
                     "and I'll continue; nothing was ordered."),
        "available_lenses": [o["label"] for o in skills.lens_options()],
    }


def _pin_ok(pincode):
    pin = skills.get_pin(pincode)
    return bool(pin and pin.get("serviceable"))


def _pin_unserviceable_card(pincode):
    examples = skills.serviceable_pins(limit=3, exclude=pincode)
    ex_txt = ", ".join(examples) if examples else "560001, 400001, 110001"
    return {
        "type": "clarify",
        "question": (f"Sorry — we don't deliver to PIN {pincode} yet, so I can't "
                     f"take an order there. Please send a different 6-digit "
                     f"delivery PIN (serviceable examples: {ex_txt})."),
        "missing": ["pincode"],
        "ask": "pincode",
        "locked": {},
    }


_FILTER_NAMES = {
    "colors": ("colour", "colours"),
    "shapes": ("shape", "shapes"),
    "material": ("material", "materials"),
    "frame_size": ("size", "sizes"),
    "frame_type": ("frame type", "frame types"),
    "gender": ("gender", "genders"),
    "brand": ("brand", "brands"),
}


def _catalog_value(c, field):
    return {
        "colors": c.get("frame_color"),
        "shapes": c.get("frame_shape"),
        "material": c.get("frame_material"),
        "frame_size": c.get("frame_size"),
        "frame_type": c.get("frame_type"),
        "gender": c.get("product_gender"),
        "brand": c.get("brand"),
    }.get(field)


def _available_values(field, state):
    size = (state.get("frame_size") or "").lower()
    counts = {}
    for c in skills.load_catalog():
        if size and (c.get("frame_size") or "").lower() != size:
            continue
        if "sunglass" in (c.get("classification") or "").lower() \
                and not state.get("wants_sunglasses"):
            continue
        v = _catalog_value(c, field)
        if v:
            counts[v] = counts.get(v, 0) + 1
    return [k for k, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def _early_unavailable_intro(state, slots, trace, stock):
    """Say a requested frame value is unavailable right away, instead of making
    the user fill PIN/budget/delivery first."""
    asked_keys = [k for k in ("colors", "shapes", "material", "frame_size",
                              "frame_type", "gender", "brand")
                  if slots.get(k)]
    if not asked_keys:
        return None
    probe = _search_of(state)
    if not any(probe.get(k) for k in ("frame_size", "shapes", "colors", "gender",
                                      "material", "frame_type", "brand")):
        return None
    if skills.filter_catalog(probe, trace, limit=1, stock=stock):
        return None
    culprit = None
    combined_only = True
    for k in asked_keys:
        trial = dict(probe)
        trial[k] = None
        if skills.filter_catalog(trial, trace, limit=1, stock=stock):
            culprit = k
            combined_only = False
            break
    if culprit is None:
        culprit = asked_keys[0]
    wanted = state.get(culprit)
    if isinstance(wanted, list):
        wanted = ", ".join(str(v) for v in wanted)
    noun, plural = _FILTER_NAMES.get(culprit, (culprit, culprit))
    avail = _available_values(culprit, state)[:6]
    avail_txt = ", ".join(avail) if avail else "other values"
    state.pop(culprit, None)
    if combined_only:
        return (f"Sorry — no frame matches {wanted} together with your other "
                f"filters. Available {plural}: {avail_txt}. Pick one and I'll "
                "continue — nothing was ordered.")
    return (f"Sorry — we don't have {wanted} {noun} in stock. Available "
            f"{plural}: {avail_txt}. Pick one and I'll continue.")


def _format_error_intro(state, slots, message):
    """When the answer to the question we just asked is malformed, say so and
    stay on that same question."""
    asked = (state.get("pending_missing") or [None])[0]
    if state.get("awaiting") != "details" or not asked:
        return None
    q = (message or "").strip().lower()
    if not q:
        return None
    other = any(slots.get(k) for k in _TURN_KEYS if k != "use_case")
    if asked == "pincode" and not slots.get("pincode"):
        if re.search(r"\d", q) or (not other and len(q) <= 8):
            return ("That's not a valid PIN format — a delivery PIN has exactly "
                    "6 digits (for example 560001).")
    if asked == "budget" and not slots.get("budget_paise") \
            and not slots.get("budget_any") and not other \
            and re.search(r"\d|₹|rs\.?|inr|budget|thousand|lakh|\bk\b|"
                          r"under|below|around|max|upto|up to|spend|rupee", q):
        return ("I couldn't read that as a budget — please give a rupee amount "
                "like 'under ₹2,000', or say 'no budget'.")
    if asked == "delivery" and not slots.get("deadline_iso") \
            and not slots.get("delivery_flexible") and not other \
            and re.search(r"day|week|month|mon|tue|wed|thu|fri|sat|sun|"
                          r"tomorrow|today|next|asap|\bby\b|\d", q):
        return ("I couldn't read that delivery date — try 'by Friday', "
                "'tomorrow', 'in 3 days' or 'anytime'.")
    if not slots.get("rx") and re.search(r"\d", q) \
            and re.search(r"sph|cyl|axis|\bpd\b|prescri|power|eyesight", q) \
            and not any(slots.get(k) for k in (
                "pincode", "budget_paise", "frame_size", "shapes", "colors",
                "frame_type", "deadline_iso", "delivery_flexible",
                "selection_ordinal", "affirmative", "payment_status")):
        return ("That prescription isn't in a format I can read — use R SPH "
                "-2.00 CYL -0.50 AXIS 90, L SPH -2.25 CYL -0.25 AXIS 180, PD 63.")
    return None


def _interruption_card(state, note=None):
    missing = _missing_fields(state)
    if missing:
        card = _clarify_card(
            missing, state,
            intro="Let's finish this order first — I won't move to payment until "
                  "all details are in")
    else:
        card = {
            "type": "clarify",
            "question": ("Let's finish this order first — confirm the selected option "
                         "(or tell me what to change) and then I'll help with that."),
            "missing": [],
            "locked": {},
        }
    card["interrupted"] = True
    if note:
        card["question"] += f" ({note})"
    return card


def _personal_rank(cands, state):
    face = (state.get("face_shape") or "").title()
    comp = (state.get("complexion") or "").title()
    if not face and not comp:
        return cands
    pref_shapes = {
        "Round": {"rectangle", "square", "cat eye", "geometric"},
        "Square": {"round", "oval", "cat eye", "aviator"},
        "Oval": {"rectangle", "round", "aviator", "square"},
        "Heart": {"round", "oval", "aviator", "cat eye"},
        "Diamond": {"cat eye", "oval", "round", "aviator"},
        "Oblong": {"square", "rectangle", "clubmaster", "geometric"},
    }.get(face, set())
    pref_colors = {
        "Fair": {"black", "brown", "blue", "tortoise", "rose gold", "grey"},
        "Medium": {"brown", "gold", "tortoise", "gunmetal", "black"},
        "Wheatish": {"brown", "gold", "tortoise", "gunmetal", "blue"},
        "Dusky": {"gold", "silver", "black", "transparent", "brown"},
    }.get(comp, set())

    def score(c):
        s = 0
        if (c.get("frame_shape") or "").lower() in pref_shapes:
            s += 2
        if (c.get("frame_color") or "").lower() in pref_colors:
            s += 1
        return -s

    return sorted(cands, key=score)


def _option_card(row, pricing, pin, lens_type, rules, state):
    lens_line = next((i for i in pricing.get("items", [])
                      if i["sku_id"] == row["sku_id"]), {})
    eta_label = None
    eta_latest = None
    deadline_missed = False
    if pin and pin["serviceable"]:
        earliest = date.today() + timedelta(days=pin["min_days"])
        latest = date.today() + timedelta(days=pin["max_days"])
        eta_label = f"{earliest.strftime('%d %b')}–{latest.strftime('%d %b')}"
        eta_latest = latest.isoformat()
        if state.get("deadline_iso"):
            deadline_missed = latest.isoformat() > state["deadline_iso"]
            if deadline_missed:
                eta_label += " (after your deadline)"
    subtotal = pricing.get("subtotal_paise")
    total = subtotal if subtotal is not None else pricing.get("total_paise")
    return {
        "sku_id": row["sku_id"],
        "title": row["title"],
        "image_url": row.get("image_url"),
        "brand": row["brand"],
        "frame_color": row["frame_color"],
        "frame_shape": row["frame_shape"],
        "frame_size": row["frame_size"],
        "frame_material": row["frame_material"],
        "size_band": (row["frame_size"] or "").lower(),
        "shape": (row["frame_shape"] or "").lower(),
        "color": "brown" if "brown" in (row["frame_color"] or "").lower()
        else (row["frame_color"] or "").lower(),
        "rating": float(row["rating"]) if row.get("rating") else None,
        "atp_qty": row["atp_qty"],
        "frame_paise": row["price_paise"],
        "lens_type": lens_type,
        "lens_label": _lens_label(lens_type, rules),
        "lens_paise": lens_line.get("lens_paise", 0),
        "subtotal_paise": subtotal,
        "discount_paise": None,
        "total_paise": total,
        "final_payable_paise": total,
        "total_label": fmt_inr(total),
        "applied_offers": [],
        "eta_label": eta_label,
        "eta_max_days": pin["max_days"] if pin else None,
        "eta_latest_date": eta_latest,
        "deadline_missed": deadline_missed,
        "pincode": state.get("pincode"),
        "cod_eligible": (total or 0) <= rules["cod_max_paise"],
    }


def _summary_text(state):
    bits = []
    if state.get("colors"):
        bits.append(state["colors"][0].lower())
    if state.get("shapes"):
        bits.append(state["shapes"][0].lower())
    if state.get("frame_size"):
        bits.append(f"{state['frame_size'].lower()} size")
    if state.get("frame_type"):
        bits.append(state["frame_type"].lower())
    if state.get("material"):
        bits.append(state["material"].lower())
    if state.get("lightweight"):
        bits.append("lightweight")
    if state.get("use_case") and state["use_case"] not in ("casual",):
        bits.append(f"for {state['use_case']}")
    if state.get("budget_paise"):
        bits.append(f"under {fmt_inr(state['budget_paise'])}")
    if state.get("blue_cut"):
        bits.append("blue-cut lenses")
    elif state.get("rx_mode") or state.get("rx"):
        bits.append("prescription lenses")
    else:
        bits.append("zero power")
    return ", ".join(bits)


def _search_of(state):
    return {
        "frame_size": state.get("frame_size"), "shapes": state.get("shapes"),
        "colors": state.get("colors"), "gender": state.get("gender"),
        "material": state.get("material"), "frame_type": state.get("frame_type"),
        "brand": state.get("brand"),
        "lightweight": state.get("lightweight", False),
        "exclude_sunglasses": not state.get("wants_sunglasses", False),
    }


def _relaxed_search(state, trace, stock=None):
    base = _search_of(state)
    attempts = []
    for drop in ("colors", "shapes", "material", "frame_size"):
        trial = {k: v for k, v in base.items() if k != drop}
        cands = skills.filter_catalog(trial, trace, limit=6, stock=stock)
        if cands:
            attempts.append({"dropped": drop, "cands": cands})
    return attempts


def _search_and_quote(state, trace, limit=3, stock=None):
    rules = skills.load_rules()
    if not _pin_ok(state.get("pincode")):
        return [], {"reason": "pin_unserviceable", "rules": rules,
                    "pincode": state.get("pincode")}
    search = _search_of(state)
    cands = skills.filter_catalog(search, trace, limit=200, stock=stock)
    if not cands:
        return [], {"reason": "no_match", "rules": rules, "search": search,
                    "relaxed": _relaxed_search(state, trace, stock=stock)}
    matched_count = len(cands)
    cands = _personal_rank(cands, state)
    lens_type = _lens_for(state)
    prices = skills.price_candidates(cands[:24], lens_type, 1,
                                     state.get("has_active_gold", False), trace)
    pin = skills.get_pin(state.get("pincode"))
    budget = state.get("budget_paise")
    options = []
    dropped_budget = 0
    for row in cands[:24]:
        p = prices.get(row["sku_id"]) or {}
        if p.get("error"):
            continue
        if budget is not None and (p.get("subtotal_paise") or p["total_paise"]) > budget:
            dropped_budget += 1
            continue
        options.append(_option_card(row, p, pin, lens_type, rules, state))
        if len(options) >= limit:
            break
    if options:
        rx_arg = (state.get("rx")
                  if state.get("rx_mode") == "new_rx" and state.get("rx")
                  else "ON_FILE" if state.get("rx_mode") == "saved_rx" else None)
        skills.check_rx_compatibility(cands[0], rx_arg, lens_type, trace,
                                      label="PRIMARY")
        skills.check_stock_and_eta(
            state.get("pincode"),
            [{"sku_id": o["sku_id"], "qty": 1, "atp_qty": o["atp_qty"]}
             for o in options], trace,
            max_eta_days=state.get("max_eta_days"),
            deadline_iso=state.get("deadline_iso"))
    style_note = None
    if state.get("face_shape") or state.get("complexion"):
        bits = []
        if state.get("face_shape"):
            bits.append(f"{state['face_shape']} face")
        if state.get("complexion"):
            bits.append(f"{state['complexion']} complexion")
        style_note = "Ranked for your " + " and ".join(bits)
    meta = {"reason": "ok" if options else "budget_miss", "rules": rules,
            "search": search, "candidate_count": matched_count,
            "style_note": style_note,
            "over_budget": dropped_budget, "pin": pin, "lens_type": lens_type,
            "budget_paise": budget, "relaxed": (
                _relaxed_search(state, trace, stock=stock)
                if not options else [])}
    return options, meta


def _relax_card(state, meta, trace=None):
    if meta.get("reason") == "pin_unserviceable":
        return _pin_unserviceable_card(meta.get("pincode") or
                                       state.pop("pincode", None))
    human = {"colors": "colour", "shapes": "shape", "material": "material",
             "frame_size": "size"}
    relaxed = meta.get("relaxed") or []
    pairs = [(a["dropped"], c) for a in relaxed for c in a["cands"][:2]]
    prices = {}
    if pairs:
        try:
            t = trace if trace is not None else skills.Trace(state.get("session_id"))
            prices = skills.price_candidates(
                [c for _, c in pairs], meta.get("lens_type") or _lens_for(state),
                1, state.get("has_active_gold", False), t)
        except Exception:
            prices = {}
    alts = []
    for dropped, c in pairs:
        p = prices.get(c["sku_id"]) or {}
        total = p.get("subtotal_paise") or p.get("total_paise") or (c["price_paise"] + 49900)
        alts.append({
            "sku_id": c["sku_id"], "title": c["title"],
            "image_url": c.get("image_url"),
            "frame_color": c["frame_color"], "frame_shape": c["frame_shape"],
            "frame_size": c["frame_size"], "relaxed": human.get(dropped, dropped),
            "total_paise": total, "frame_price_paise": c["price_paise"],
            "price_label": fmt_inr(total) + " all-in",
        })
    dropped_list = sorted({a["dropped"] for a in relaxed})
    if meta["reason"] == "budget_miss":
        return {
            "type": "no_match", "reason": "budget",
            "question": (
                f"No match under {fmt_inr(meta['budget_paise'])} all-in "
                f"({meta['over_budget']} frames matched your filters but priced "
                "above budget). I won't show a frame-only price as if it fit. "
                "Closest options below relax one constraint:"),
            "relaxed": [human[d] for d in dropped_list],
            "relaxed_keys": dropped_list,
            "alternatives": alts[:4],
        }
    return {
        "type": "no_match", "reason": "filters",
        "question": ("No frame matched every filter. Closest matches drop: "
                     + ", ".join(human[d] for d in dropped_list)
                     + ". Tell me which filter to relax and I'll re-search."),
        "relaxed": [human[d] for d in dropped_list],
        "relaxed_keys": dropped_list,
        "alternatives": alts[:4],
    }


def _build_basket(state, picks):
    basket = []
    for opt, wearer in picks:
        lens_type = _lens_for(state, wearer) if wearer else opt["lens_type"]
        basket.append({
            "sku_id": opt["sku_id"], "title": opt["title"], "qty": 1,
            "lens_type": lens_type,
            "wearer_id": wearer["id"] if wearer else "PRIMARY",
            "wearer_label": (wearer or {}).get("label", "you"),
            "frame_paise": opt["frame_paise"],
        })
    return basket


_CART_RX_LENSES = ("SINGLE_VISION", "BIFOCAL", "PROGRESSIVE")
_CART_SKU_RE = re.compile(r"\bSKU[-_ ]?([A-Z0-9-]{3,})\b", re.I)
_CART_TARGET_RE = re.compile(
    r"\b(?:this|current|selected|wearing|showing|mirror|it|same)\b", re.I)
_CART_STOP = {
    "the", "and", "for", "with", "this", "that", "these", "those", "one",
    "frame", "frames", "pair", "pairs", "glasses", "spectacles", "specs",
    "add", "put", "save", "stash", "throw", "drop", "move", "into", "to",
    "my", "our", "bag", "cart", "basket", "please", "also", "too", "want",
    "like", "would", "could", "can", "get", "buy", "take", "another",
}


def _cart_price_rows(state):
    lines = cart.items(state)
    if not lines:
        return {}
    rows = db.query(
        "select sku_id, title, brand, price_paise from catalog "
        "where sku_id = any(%s)", [[ln["sku_id"] for ln in lines]])
    return {r["sku_id"]: r for r in rows}


def _cart_card(state, note=None):
    rows = _cart_price_rows(state)
    prices = {}
    for ln in cart.items(state):
        r = rows.get(ln["sku_id"], {})
        paise = int(r.get("price_paise") or ln.get("frame_paise") or 0)
        prices[ln["id"]] = {"total_paise": paise * int(ln.get("qty") or 1)}
    rules = skills.load_rules()
    labels = {k: v["label"] for k, v in rules["lens_addons"].items()}
    card = cart.card(state, lens_labels=labels, prices=prices,
                     pincode=state.get("pincode"))
    missing = []
    if not state.get("pincode"):
        missing.append("pincode")
    for ln in cart.items(state):
        if not ln.get("lens_type"):
            missing.append(f"lens:{ln['id']}")
        elif str(ln["lens_type"]).startswith(_CART_RX_LENSES) \
                and not ln.get("rx") and state.get("rx_mode") != "saved_rx":
            missing.append(f"rx:{ln['id']}")
    card["missing"] = missing
    if note:
        card["question"] = f"{note} {card.get('question', '')}".strip()
    return card


def _cart_target_row(state, slots, message):
    m = _CART_SKU_RE.search(message or "")
    if m:
        row = db.one("select * from catalog where upper(sku_id) = %s",
                     [f"SKU-{m.group(1).upper()}"])
        if not row:
            row = db.one("select * from catalog where upper(sku_id) = %s",
                         [m.group(1).upper()])
        if row:
            return row
    sku = slots.get("selected_sku") or state.get("selected_sku")
    low = (message or "").lower()
    if sku and (_CART_TARGET_RE.search(low) or not _cart_words(low)):
        row = db.one("select * from catalog where sku_id = %s", [sku])
        if row:
            return row
    words = _cart_words(low)
    if words:
        cols = ("title", "brand", "frame_shape", "frame_color")
        clauses = " and ".join(
            "(" + " || ' ' || ".join(f"lower(coalesce({c},''))" for c in cols)
            + ") like %s" for _ in words)
        rows = db.query(
            f"select * from catalog where {clauses} order by sku_id limit 5",
            [f"%{w}%" for w in words])
        if rows:
            return rows[0]
    return None


def _cart_words(low):
    return [w for w in re.findall(r"[a-z0-9]+", low or "")
            if len(w) >= 3 and w not in _CART_STOP][:5]


def _cart_default_lens(state, message):
    lens = cart.lens_from_text(message or "")
    if lens:
        return lens
    if state.get("other_lens"):
        return state["other_lens"]
    has_rx = bool(state.get("rx")) or state.get("rx_mode") in ("new_rx", "saved_rx")
    if has_rx or state.get("prescription_lens"):
        base = str(state.get("prescription_lens") or "SINGLE_VISION").upper()
        if base not in _CART_RX_LENSES:
            base = "SINGLE_VISION"
        if state.get("blue_cut") and base == "SINGLE_VISION":
            return "SINGLE_VISION_BLUE_CUT"
        return base
    if state.get("blue_cut"):
        return "BLUE_CUT"
    return None


def _cart_basket(state):
    basket = []
    for ln in cart.items(state):
        lens = ln.get("lens_type") or "ZERO_POWER"
        rx = ln.get("rx")
        basket.append({
            "sku_id": ln["sku_id"], "title": ln.get("title") or ln["sku_id"],
            "qty": int(ln.get("qty") or 1),
            "lens_type": lens,
            "wearer_id": "PRIMARY",
            "wearer_label": ln.get("wearer_label") or "you",
            "frame_paise": int(ln.get("frame_paise") or 0),
            "rx": rx,
            "rx_mode": ln.get("rx_mode") or ("new_rx" if rx else None),
            "prescription_ref": ln.get("prescription_ref"),
            "line_id": ln.get("id"),
        })
    return basket


def _cart_checkout_missing(state):
    missing = []
    if not state.get("pincode"):
        missing.append(("pincode", "your 6-digit delivery PIN code"))
    rules = skills.load_rules()
    labels = {k: v["label"] for k, v in rules["lens_addons"].items()}
    for ln in cart.items(state):
        title = ln.get("title") or ln["sku_id"]
        if not ln.get("lens_type"):
            missing.append((f"lens:{ln['id']}",
                            f"the lens for {title} (zero-power, blue-cut, "
                            "single vision, bifocal or progressive)"))
        elif str(ln["lens_type"]).startswith(_CART_RX_LENSES) \
                and not ln.get("rx") and state.get("rx_mode") != "saved_rx":
            missing.append((f"rx:{ln['id']}",
                            f"the prescription for {title} "
                            f"({labels.get(ln['lens_type'], ln['lens_type'])})"))
    if not state.get("deadline_iso") and state.get("max_eta_days") is None \
            and not state.get("delivery_flexible"):
        missing.append(("delivery", "when you need delivery by (e.g. 'by "
                        "Friday', 'tomorrow', or 'anytime')"))
    return missing


def _handle_cart(state, plan, slots, trace, message, today):
    op = plan.cart_op
    if op == "view":
        return "cart", _cart_card(state)
    if op == "clear":
        state["cart"] = []
        state["cart_checkout"] = False
        state["basket_from_cart"] = False
        state["multi_buy_target"] = None
        return "cart", _cart_card(state, note="Bag cleared.")
    if op == "multi_buy":
        n = max(2, min(int(plan.cart_qty or 2), 10))
        have = cart.count(state)
        state["multi_buy_target"] = n
        state["cart_checkout"] = False
        card = _cart_card(state)
        if have:
            note = (f"Building a bag of {n} frames — {have} already in your bag. "
                    f"Pick frame {have + 1} of {n} on the Mirror and say 'add this "
                    "to my bag', or name it.")
        else:
            note = (f"Sure — let's build a bag of {n} frames. Pick the first frame "
                    "on the Mirror and say 'add this to my bag', or tell me its "
                    "name or SKU.")
        card["question"] = f"{note} {card.get('question', '')}".strip()
        return "cart", card
    if op in ("remove", "set_lens", "apply_rx"):
        sel = {"all": True} if plan.cart_all else cart.parse_selector(
            plan.cart_selector or message)
        targets = cart.resolve(
            state, sel,
            context_id=slots.get("selected_sku") or state.get("selected_sku"))
        if not targets:
            return "clarify", {
                "type": "clarify",
                "question": ("I couldn't match that to an item in your bag. Tell "
                             "me the item number (1, 2, ...) or its name."),
            }
        if op == "remove":
            ids = {t["id"] for t in targets}
            state["cart"] = [ln for ln in cart.items(state)
                             if ln.get("id") not in ids]
            names = ", ".join(t.get("title") or t["sku_id"] for t in targets)
            return "cart", _cart_card(state, note=f"Removed {names}.")
        if op == "set_lens":
            lens = plan_value = getattr(plan, "cart_lens", None) \
                or cart.lens_from_text(message or "") \
                or slots.get("lens_type")
            if not lens:
                return "clarify", {
                    "type": "clarify",
                    "question": "Which lens should I set? Zero-power, blue-cut, "
                                "single vision, bifocal or progressive.",
                }
            cart.apply_lens(state, lens, selector=sel,
                            context_id=state.get("selected_sku"))
            names = ", ".join(t.get("title") or t["sku_id"] for t in targets)
            return "cart", _cart_card(
                state, note=f"Set {names} to {str(lens).replace('_', ' ').title()}.")
        rx = slots.get("rx") or state.get("rx")
        mode = slots.get("rx_mode") or state.get("rx_mode")
        for t in targets:
            if rx:
                t["rx"] = rx
                t["rx_mode"] = "new_rx"
            elif mode == "saved_rx" and state.get("saved_rx"):
                t["rx"] = state["saved_rx"]
                t["rx_mode"] = "saved_rx"
        return "cart", _cart_card(state, note="Applied the prescription.")
    if op == "add":
        if plan.cart_qty and int(plan.cart_qty) > 1 and not state.get(
                "multi_buy_target"):
            state["multi_buy_target"] = min(int(plan.cart_qty), 10)
        row = _cart_target_row(state, slots, plan.cart_selector or message)
        if not row:
            return "clarify", {
                "type": "clarify",
                "question": ("Which frame should I add to your bag? Pick it on "
                             "the Mirror and say 'add this to my bag', or give "
                             "me its name or SKU."),
            }
        lens = _cart_default_lens(state, message)
        rx = None
        rx_mode = None
        if lens and str(lens).startswith(_CART_RX_LENSES):
            if state.get("rx"):
                rx, rx_mode = state["rx"], "new_rx"
            elif state.get("rx_mode") == "saved_rx" and state.get("saved_rx"):
                rx, rx_mode = state["saved_rx"], "saved_rx"
        line = cart.add_item(state, row, lens_type=lens, rx=rx)
        if rx_mode:
            line["rx_mode"] = rx_mode
        n = cart.count(state)
        target = state.get("multi_buy_target")
        title = row.get("title") or row["sku_id"]
        if target and n < int(target):
            note = (f"Added {title} — {n} of {target} in your bag. Now pick "
                    f"frame {n + 1} of {target} and say 'add this to my bag'.")
            card = _cart_card(state, note=note)
            card["question"] = f"{note} {card.get('question', '')}".strip()
            return "cart", card
        if target and n >= int(target):
            state["multi_buy_target"] = None
            note = (f"Added {title}. Your bag has all {n} frames — say 'checkout' "
                    "to place the order, or tell me what to change.")
            card = _cart_card(state, note=note)
            card["question"] = f"{note} {card.get('question', '')}".strip()
            return "cart", card
        return "cart", _cart_card(state, note=f"Added {title} to your bag.")
    if op == "checkout":
        if not cart.items(state):
            return "cart", _cart_card(state)
        state["cart_checkout"] = True
        state["cart"] = state.get("cart")
        # A lens stated with the other checkout details applies to the first
        # line still needing one, or to every blank line for "both/all/same".
        lens_msg = cart.lens_from_text(message or "")
        if lens_msg:
            blank = [ln for ln in cart.items(state) if not ln.get("lens_type")]
            if blank:
                both = bool(re.search(r"\b(both|all|same|each)\b",
                                      (message or "").lower()))
                same_wearer = len({(ln.get("wearer_label") or "you")
                                   for ln in blank}) == 1
                for ln in (blank if (both or same_wearer) else blank[:1]):
                    ln["lens_type"] = lens_msg
                    if not cart.needs_rx(lens_msg):
                        ln["rx"] = None
                        ln["rx_mode"] = None
                state.pop("pending_cart_line", None)
        missing = _cart_checkout_missing(state)
        if missing:
            state["awaiting"] = "details"
            state["pending_missing"] = [k for k, _ in missing]
            first_key, first_label = missing[0]
            if first_key.startswith("rx:"):
                line_id = first_key.split(":", 1)[1]
                state["pending_cart_line"] = line_id
                line = next((ln for ln in cart.items(state)
                             if ln.get("id") == line_id), None)
                title = (line or {}).get("title") or (line or {}).get("sku_id")
                card = _clarify_card(missing, state,
                                     intro=f"Before payment I still need")
                card["question"] = (
                    f"For {title}, I need {first_label}. Share your prescription "
                    "(right and left SPH/CYL/AXIS, or just 'zero power').")
                card["ask"] = "rx"
                card["failing_field"] = "rx"
                return "clarify", card
            if first_key.startswith("lens:"):
                line_id = first_key.split(":", 1)[1]
                state["pending_cart_line"] = line_id
                line = next((ln for ln in cart.items(state)
                             if ln.get("id") == line_id), None)
                title = (line or {}).get("title") or (line or {}).get("sku_id")
                card = _clarify_card(missing, state,
                                     intro="Before payment I still need")
                card["question"] = (
                    f"For {title}, which lens should I add? Zero-power, "
                    "blue-cut, single vision, bifocal or progressive.")
                card["ask"] = "lens"
                card["failing_field"] = "lens"
                return "clarify", card
            state["pending_missing"] = [k for k, _ in missing]
            return "clarify", _clarify_card(missing, state,
                                            intro="Before payment I still need")
        state["basket"] = _cart_basket(state)
        state["basket_from_cart"] = True
        state["awaiting"] = "confirm"
        state["pending_missing"] = []
        state.pop("pending_cart_line", None)
        card = _confirm_card(state, trace, state.get("payment_status"))
        return card.get("type") or "confirm", card
    return "cart", _cart_card(state)


def _rx_gate(state, basket, trace):
    rules = skills.load_rules()
    verdicts = []
    rows = {r["sku_id"]: r for r in db.query(
        "select * from catalog where sku_id = any(%s)",
        [[b["sku_id"] for b in basket]])}
    for line in basket:
        wearer = next((w for w in state.get("wearers", [])
                       if w["id"] == line["wearer_id"]), None)
        rx = line.get("rx") if line.get("rx") is not None else _rx_for(state, wearer)
        v = skills.check_rx_compatibility(
            rows.get(line["sku_id"], {}), rx, line["lens_type"], trace,
            label=line["wearer_id"])
        verdicts.append({"sku_id": line["sku_id"],
                         "wearer_id": line["wearer_id"], **v})
        if v["status"] == "HARD_FAIL":
            return False, _escalation_card(v, verdicts), verdicts
        if v["status"] == "NEED_RX":
            return False, {
                "type": "clarify",
                "question": ("I need the prescription values to continue — SPH for "
                             "both eyes, CYL/AXIS if written, and PD (missing: "
                             + ", ".join(v.get("issues", []))
                             + "). I never guess these."),
                "missing_rx": v.get("issues", []),
            }, verdicts
    return True, None, verdicts


def _escalation_card(verdict, verdicts):
    issues = verdict.get("issues", [])
    human = {
        "rimless_high_power": "high power is not safe in rimless frames",
        "power_above_catalog_range": "power is above the range we can auto-fulfil",
        "pd_missing": "PD is missing",
        "axis_missing": "CYL is written but AXIS is missing",
        "od_axis_missing": "CYL is written but AXIS is missing for one eye",
        "os_axis_missing": "CYL is written but AXIS is missing for one eye",
        "od_sph_missing": "SPH is missing for one eye",
        "os_sph_missing": "SPH is missing for one eye",
    }
    why = "; ".join(human.get(i, i.replace("_", " ")) for i in issues)
    return {
        "type": "optician_escalation",
        "question": ("I can't auto-build this order — " + why + ". I won't guess "
                     "missing values. I've flagged it for an optician: want an "
                     "optician review, or should I show full-rim frames that suit "
                     "higher powers once you have the full prescription?"),
        "issues": issues, "verdicts": verdicts,
    }


def _veto_card(violations, pricing):
    parts = []
    for v in violations:
        if v.startswith("budget_exceeded"):
            t, b = v.split(":")[1].split(">")
            parts.append(f"total {fmt_inr(int(t))} is over your {fmt_inr(int(b))} budget")
        elif v.startswith("eta_breach"):
            parts.append("the deadline can't be met for this PIN")
        elif v.startswith("pin_serviceable"):
            parts.append("we don't deliver to this PIN yet")
        elif v.startswith("cod_not_eligible"):
            parts.append("COD isn't available at this total")
        elif v == "gold_consent_required":
            parts.append("Gold membership needs your explicit yes")
        elif v.startswith("stock_insufficient"):
            parts.append("stock is not available")
        else:
            parts.append(v.replace("_", " "))
    return {
        "type": "guard_veto",
        "question": ("I blocked this order before payment: " + "; ".join(parts)
                     + ". Nothing was charged. Change the constraint and I'll "
                       "re-verify."),
        "violations": violations,
    }


def _commit(state, trace, *, payment_status, use_gold, idempotency_key=None):
    if not _pin_ok(state.get("pincode")):
        bad_pin = state.pop("pincode", None)
        state["basket"] = []
        state["awaiting"] = "details"
        state["pending_missing"] = ["pincode"]
        return {"type": "clarify", "card": _pin_unserviceable_card(bad_pin),
                "guard": {"verdict": "VETO"}}
    basket = state["basket"]
    items = []
    for b in basket:
        wearer = next((w for w in state.get("wearers", [])
                       if w["id"] == b["wearer_id"]), None)
        is_rx = (b.get("rx") is not None
                 or state.get("rx_mode") == "saved_rx"
                 or (wearer and wearer.get("rx_mode") == "saved_rx")
                 or b["lens_type"] not in ("ZERO_POWER", "BLUE_CUT", "ANTI_GLARE",
                                           "PHOTOCHROMIC"))
        item = {"sku_id": b["sku_id"], "qty": b["qty"],
                "lens_type": b["lens_type"], "wearer_id": b["wearer_id"],
                "rx_verified": bool(is_rx)}
        if is_rx:
            item["prescription_ref"] = (
                b.get("prescription_ref")
                or (state.get("saved_rx_id") if b.get("rx") is None
                    and state.get("rx_mode") == "saved_rx" else None)
                or "RX_ON_FILE")
        items.append(item)
    pre_missing = _missing_fields(state)
    if pre_missing:
        state["awaiting"] = "details"
        state["pending_missing"] = [k for k, _ in pre_missing]
        return {
            "type": "clarify",
            "card": _clarify_card(pre_missing, state,
                                  intro="Before payment I still need"),
            "guard": {"verdict": "VETO_GATE"},
        }
    ok, card, verdicts = _rx_gate(state, basket, trace)
    if not ok:
        field = card.get("failing_field") or card.get("ask") or "rx"
        state["awaiting"] = state.get("awaiting") or "confirm"
        state["pending_missing"] = [field]
        card["failing_field"] = field
        card.setdefault("missing", [field])
        card["locked"] = _active_constraints(state)
        return {"type": card["type"], "card": card, "guard": {"verdict": "VETO"}}
    pricing = skills.price_basket(items, state.get("has_active_gold", False),
                                  use_gold, trace)
    total = pricing["total_paise"]
    rules = skills.load_rules()
    pin = skills.get_pin(state.get("pincode"))
    g = guard.guard_quote(
        pricing=pricing, budget_paise=state.get("budget_paise"), pin_row=pin,
        max_eta_days=state.get("max_eta_days"), stock_ok=True,
        gold_consent=bool(use_gold),
        has_active_gold=bool(state.get("has_active_gold")),
        payment_status=payment_status, cod_max_paise=rules["cod_max_paise"])
    trace.add(0, "guard_gate", {"total_paise": total, "use_gold": use_gold,
                                "payment_status": payment_status}, g, 0,
              guard_verdict=g["verdict"])
    if g["verdict"] == "VETO":
        violations = g["violations"] or []
        field = next((_reason_field(v) for v in violations if _reason_field(v)),
                     "constraint")
        state["awaiting"] = state.get("awaiting") or "confirm"
        state["pending_missing"] = [field]
        card = _veto_card(violations, pricing)
        card["failing_field"] = field
        card["missing"] = [field]
        card["locked"] = _active_constraints(state)
        return {"type": "guard_veto", "card": card,
                "guard": g, "pricing": pricing}
    eta = skills.check_stock_and_eta(
        state.get("pincode"),
        [{"sku_id": b["sku_id"], "qty": b["qty"]} for b in basket], trace,
        deadline_iso=state.get("deadline_iso"))
    max_eta = state.get("max_eta_days") or 15
    quoted = state.get("quoted_total_paise")
    quoted_basis = state.get("quoted_use_gold")
    expected = (quoted if quoted is not None
                and (quoted_basis is None or bool(quoted_basis) == bool(use_gold))
                else total)
    key = idempotency_key or _mk_key(state["session_id"], items, total, use_gold)
    res = skills.commit_cart(
        idempotency_key=key, session_id=state["session_id"], items=items,
        pincode=state["pincode"], expected_total_paise=expected,
        max_eta_days=max_eta, customer_id=state.get("customer_id"),
        has_active_gold=bool(state.get("has_active_gold")),
        use_gold=bool(use_gold), payment_status=payment_status,
        max_budget_paise=state.get("budget_paise"), trace=trace)
    out = _commit_response(state, res, pricing, eta, payment_status, use_gold,
                           verdicts)
    card = out.get("card")
    if out.get("type") != "order" and isinstance(card, dict):
        field = (card.get("failing_field") or card.get("ask")
                 or _reason_field(card.get("reason") or res.get("reason")))
        if field:
            card.setdefault("failing_field", field)
            card.setdefault("missing", [field])
            state["pending_missing"] = [field]
        card.setdefault("locked", _active_constraints(state))
        if out.get("type") != "clarify":
            state["awaiting"] = state.get("awaiting") or "confirm"
    return out


def _commit_response(state, res, pricing, eta, payment_status, use_gold,
                     verdicts):
    if res["status"] == "COMMITTED":
        replay = bool(res.get("idempotent_replay"))
        rules = skills.load_rules()
        basket = state.get("basket") or []
        line_by_sku = {i["sku_id"]: i.get("line_paise")
                       for i in (pricing.get("items") or [])}
        titles = [
            {"title": b["title"], "sku_id": b["sku_id"],
             "lens_type": b["lens_type"],
             "lens_label": _lens_label(b["lens_type"], rules),
             "wearer_label": b.get("wearer_label", "you"),
             "total_paise": line_by_sku.get(b["sku_id"], 0)}
            for b in basket
        ] or (state.get("last_basket_titles") or [])
        state["basket"] = []
        state["awaiting"] = None
        state.pop("quoted_total_paise", None)
        state.pop("quoted_use_gold", None)
        final_total = res.get("final_payable_paise", res.get("total_paise"))
        gold_on = bool(use_gold or state.get("has_active_gold"))
        card = {
            "type": "order",
            "cart_id": res["cart_id"],
            "payment_status": payment_status,
            "payment_label": ("Cash on delivery" if payment_status == "COD_CONFIRMED"
                              else "Paid online (demo)" if payment_status == "PAID_DEMO"
                              else "Pay on delivery confirmation"),
            "total_paise": final_total,
            "final_payable_paise": final_total,
            "total_label": fmt_inr(final_total),
            "subtotal_paise": pricing.get("subtotal_paise"),
            "discount_paise": pricing.get("discount_paise", 0),
            "gold_added": res.get("gold_added", False),
            "gold_consent": gold_on,
            "has_active_gold": bool(state.get("has_active_gold")),
            "gold_fee_paise": pricing.get("gold_fee_paise", 0) if gold_on else 0,
            "gold_discount_paise": (pricing.get("gold_discount_paise", 0)
                                    if gold_on else 0),
            "no_gold_total_paise": (pricing.get("no_gold_total_paise", final_total)
                                    if gold_on else final_total),
            "gold_total_paise": pricing.get("gold_total_paise", final_total),
            "applied_offers": res.get("applied_offers", pricing.get("applied_offers", [])),
            "eta_label": eta.get("eta_label"),
            "eta_latest_date": eta.get("eta_latest_date"),
            "pincode": state.get("pincode"),
            "idempotent_replay": replay,
            "items": titles,
            "rx": verdicts,
            "question": ("Order already confirmed — no duplicate charge."
                         if replay
                         else f"Order confirmed: {fmt_inr(final_total)}. "
                              "Nothing else is charged."),
        }
        state["last_order"] = {"cart_id": res["cart_id"],
                               "total_paise": res["total_paise"],
                               "card": dict(card)}
        if state.get("basket_from_cart"):
            state["cart"] = []
            state["cart_checkout"] = False
            state["basket_from_cart"] = False
            state["multi_buy_target"] = None
            state.pop("pending_cart_line", None)
        return {"type": "order", "card": card, "guard": {"verdict": "PASS"}}
    reason = res.get("reason")
    if reason == "OUT_OF_STOCK":
        alts = res.get("alternatives", []) or []
        priced = []
        if alts:
            lens_type = (state["basket"][0]["lens_type"] if state.get("basket")
                         else "ZERO_POWER")
            prices = skills.price_candidates(
                [{"sku_id": a["sku_id"], "atp_qty": 9} for a in alts], lens_type,
                1, state.get("has_active_gold", False),
                Trace(session_id=state["session_id"]))
            for a in alts:
                p = prices.get(a["sku_id"]) or {}
                if not p.get("error"):
                    priced.append({
                        "sku_id": a["sku_id"], "title": a["title"],
                        "frame_color": a.get("frame_color"),
                        "frame_shape": a.get("frame_shape"),
                        "frame_size": a.get("frame_size"),
                        "total_label": fmt_inr(p["total_paise"]),
                        "total_paise": p["total_paise"]})
        return {"type": "recover", "card": {
            "type": "recover", "reason": "OUT_OF_STOCK",
            "question": ("That exact frame just sold out, so I did not place the "
                         "order and nothing was charged. These in-stock "
                         "alternatives use the same lens — pick one and I'll confirm:"),
            "alternatives": priced[:3],
        }, "guard": {"verdict": "PASS"}}
    if reason == "PRICE_DRIFT":
        new_total = res.get("actual_total_paise")
        state["awaiting"] = "confirm"
        state["quoted_total_paise"] = new_total
        state["quoted_use_gold"] = bool(use_gold)
        old_total = res.get("expected_total_paise")
        delta = (new_total - old_total) if (new_total is not None and old_total is not None) else None
        sign = "+" if (delta or 0) > 0 else "-"
        delta_txt = f" ({sign}{fmt_inr(abs(delta))})" if delta is not None else ""
        return {"type": "price_changed", "card": {
            "type": "price_changed", "reason": "PRICE_DRIFT",
            "approval_required": True,
            "question": ("The verified price changed while you were deciding — "
                         f"agreed {fmt_inr(old_total)}, now {fmt_inr(new_total)}"
                         f"{delta_txt}. A limited-time offer or catalog price "
                         "changed. I never silently change an agreed price. Say "
                         "'confirm' to approve the new total or 'drop it'."),
            "old_total_paise": old_total,
            "new_total_paise": new_total,
            "old_total_label": fmt_inr(old_total),
            "new_total_label": fmt_inr(new_total),
            "delta_paise": delta,
            "actual_total_paise": new_total,
            "pricing": res.get("pricing"),
            "failing_field": "price",
            "missing": ["price_approval"],
            "locked": _active_constraints(state),
        }, "guard": {"verdict": "PASS"}}
    if reason == "ETA_BREACH":
        return {"type": "recover", "card": {
            "type": "recover", "reason": "ETA_BREACH",
            "question": (f"I can't promise delivery by {state.get('deadline_label')} "
                         f"to {state.get('pincode')} — fastest verified ETA is "
                         f"{res.get('eta_max_days')} days. Change the PIN code or "
                         "push the deadline?"),
        }, "guard": {"verdict": "PASS"}}
    if reason == "PIN_UNSERVICEABLE":
        return {"type": "recover", "card": {
            "type": "recover", "reason": "PIN_UNSERVICEABLE",
            "question": (f"We don't deliver to PIN {res.get('pincode')} yet. Send a "
                         "nearby serviceable PIN (e.g. 560001, 400001, 110001) or a "
                         "different delivery address."),
        }, "guard": {"verdict": "PASS"}}
    if reason == "COD_NOT_ELIGIBLE":
        return {"type": "recover", "card": {
            "type": "recover", "reason": "COD_NOT_ELIGIBLE",
            "question": (f"Cash on delivery isn't available above "
                         f"{fmt_inr(res.get('cod_max_paise'))} — this order is "
                         f"{fmt_inr(res.get('total_paise'))}. Pay online instead, "
                         "or drop one pair to stay under the COD cap."),
            "cod_max_paise": res.get("cod_max_paise"),
            "total_paise": res.get("total_paise"),
            "failing_field": "payment",
            "missing": ["payment_method"],
        }, "guard": {"verdict": "PASS"}}
    if reason == "OVER_BUDGET":
        return {"type": "recover", "card": {
            "type": "recover", "reason": reason,
            "question": (f"Final total {fmt_inr(res.get('total_paise'))} is over "
                         f"your {fmt_inr(res.get('budget_paise'))} budget — I "
                         "stopped instead of exceeding it. Raise the budget or pick "
                         "a cheaper frame?"),
        }, "guard": {"verdict": "PASS"}}
    return {"type": "recover", "card": {
        "type": "recover", "reason": reason or "UNKNOWN",
        "question": "I couldn't place this order. Nothing was charged — try again.",
    }, "guard": {"verdict": "PASS"}}


def _gold_advice(state, trace):
    items = [{"sku_id": b["sku_id"], "qty": b["qty"], "lens_type": b["lens_type"],
              "wearer_id": b["wearer_id"]} for b in state["basket"]]
    no_gold = skills.price_basket(items, state.get("has_active_gold", False),
                                  False, trace)
    with_gold = skills.price_basket(items, state.get("has_active_gold", False),
                                    True, trace)
    worth = with_gold["total_paise"] < no_gold["total_paise"]
    return {
        "type": "gold_advice",
        "no_gold_total_paise": no_gold["total_paise"],
        "gold_total_paise": with_gold["total_paise"],
        "gold_fee_paise": with_gold["gold_fee_paise"],
        "gold_discount_paise": with_gold["gold_discount_paise"],
        "worth_it": worth,
        "question": (
            f"Without Gold: {fmt_inr(no_gold['total_paise'])}. With Gold "
            f"(₹400/yr membership + best eligible Gold offer): "
            f"{fmt_inr(with_gold['total_paise'])}. "
            + (f"Gold saves {fmt_inr(no_gold['total_paise'] - with_gold['total_paise'])} "
               "on this order — worth adding." if worth else
               f"Gold costs {fmt_inr(with_gold['total_paise'] - no_gold['total_paise'])} "
               "more on this basket — continue without Gold.")),
    }


_EDIT_FIELD_LABELS = (
    ("pincode", "PIN"), ("deadline_iso", "delivery"),
    ("delivery_flexible", "delivery"), ("max_eta_days", "delivery"),
    ("rx", "prescription"), ("rx_mode", "prescription"),
    ("prescription_lens", "lens"), ("other_lens", "lens"),
    ("blue_cut", "lens"), ("zero_power", "lens"),
    ("budget_paise", "budget"), ("budget_any", "budget"),
    ("qty", "quantity"), ("payment_status", "payment"),
)


def _describe_confirm_edit(state, edited):
    labels = []
    for key, label in _EDIT_FIELD_LABELS:
        if key in edited and label not in labels:
            labels.append(label)
    what = " and ".join(labels) if labels else "your order"
    return f"I updated the {what} and kept everything else in the order."


def _edit_rollback(state, snapshot, trace, reason):
    state.clear()
    state.update(copy.deepcopy(snapshot))
    card = _confirm_card(state, trace, state.get("payment_status"))
    if card.get("type") == "confirm":
        card["edit_note"] = reason
        card["rolled_back"] = True
        card["question"] = reason + " " + (card.get("question") or "")
    return card


def _confirm_card(state, trace, payment_status):
    if not _pin_ok(state.get("pincode")):
        bad_pin = state.pop("pincode", None)
        state["basket"] = []
        state["awaiting"] = "details"
        state["pending_missing"] = ["pincode"]
        return _pin_unserviceable_card(bad_pin)
    basket = state["basket"]
    items = [{"sku_id": b["sku_id"], "qty": b["qty"], "lens_type": b["lens_type"],
              "wearer_id": b["wearer_id"]} for b in basket]
    use_gold = state.get("gold_choice") == "with"
    has_active_gold = bool(state.get("has_active_gold"))
    pricing = skills.price_basket(items, has_active_gold,
                                  bool(use_gold or has_active_gold), trace)
    pricing_gold = None
    if not use_gold and not has_active_gold and len(basket) >= 2:
        pricing_gold = skills.price_basket(items, False, True, trace)
    gold_on = bool(use_gold or has_active_gold)
    pin = skills.get_pin(state.get("pincode"))
    rules = skills.load_rules()
    eta_label = None
    if pin and pin["serviceable"]:
        earliest = date.today() + timedelta(days=pin["min_days"])
        latest = date.today() + timedelta(days=pin["max_days"])
        eta_label = f"{earliest.strftime('%d %b')}–{latest.strftime('%d %b')}"
    ok, rx_card, verdicts = _rx_gate(state, basket, trace)
    if not ok:
        state["awaiting"] = None
        return rx_card
    total = pricing["total_paise"]
    quoted = state.get("quoted_total_paise")
    quoted_basis = state.get("quoted_use_gold")
    if quoted is not None and int(quoted) != int(total) and (
            quoted_basis is None or bool(quoted_basis) == bool(use_gold)):
        old_total = int(quoted)
        delta = total - old_total
        sign = "+" if delta > 0 else "-"
        state["quoted_total_paise"] = total
        state["quoted_use_gold"] = bool(use_gold)
        state["awaiting"] = "confirm"
        state["awaiting_payment"] = (payment_status
                                     or state.get("awaiting_payment") or "UNPAID")
        return {
            "type": "price_changed", "reason": "PRICE_DRIFT",
            "approval_required": True,
            "question": ("The verified price changed before confirmation — "
                         f"earlier {fmt_inr(old_total)}, now {fmt_inr(total)} "
                         f"({sign}{fmt_inr(abs(delta))}). Say 'confirm' to approve "
                         "the new total or 'drop it'."),
            "old_total_paise": old_total,
            "new_total_paise": total,
            "old_total_label": fmt_inr(old_total),
            "new_total_label": fmt_inr(total),
            "delta_paise": delta,
            "actual_total_paise": total,
            "pricing": pricing,
            "failing_field": "price",
            "missing": ["price_approval"],
            "locked": _active_constraints(state),
        }
    card = {
        "type": "confirm",
        "items": [{"title": b["title"], "sku_id": b["sku_id"],
                   "lens_type": b["lens_type"],
                   "lens_label": _lens_label(b["lens_type"], rules),
                   "wearer_id": b["wearer_id"],
                   "wearer_label": b.get("wearer_label", "you"),
                   "total_paise": next((i["line_paise"] for i in pricing["items"]
                                        if i["sku_id"] == b["sku_id"]), 0)}
                  for b in basket],
        "pincode": state.get("pincode"),
        "eta_label": eta_label,
        "payment_status": payment_status or "UNPAID",
        "payment_label": ("Cash on delivery" if payment_status == "COD_CONFIRMED"
                          else "Paid online (demo)" if payment_status == "PAID_DEMO"
                          else "choose payment"),
        "subtotal_paise": pricing["subtotal_paise"],
        "discount_paise": pricing["discount_paise"],
        "total_paise": total,
        "final_payable_paise": total,
        "total_label": fmt_inr(total),
        "applied_offers": pricing.get("applied_offers", []),
        "gold_consent": gold_on,
        "has_active_gold": has_active_gold,
        "gold_fee_paise": pricing.get("gold_fee_paise", 0) if gold_on else 0,
        "gold_discount_paise": (pricing.get("gold_discount_paise", 0)
                                if gold_on else 0),
        "no_gold_total_paise": (pricing.get("no_gold_total_paise", total)
                                if gold_on else total),
        "gold_total_paise": pricing.get("gold_total_paise", total),
        "basket_a_total_paise": total,
        "basket_b_total_paise": (pricing_gold["total_paise"]
                                 if pricing_gold else None),
        "basket_b_label": (fmt_inr(pricing_gold["total_paise"])
                           if pricing_gold else None),
        "gold_savings_paise": (total - pricing_gold["total_paise"]
                               if pricing_gold else None),
        "guard_checks": {
            "pin_serviceable": bool(pin and pin["serviceable"]),
            "cod_eligible": total <= rules["cod_max_paise"],
            "budget_ok": True,
        },
        "verdicts": verdicts,
        "question": ("Reply 'confirm' to place the order — nothing is charged "
                     "until you do."),
    }
    if state.get("rx_mode") == "saved_rx" and state.get("saved_rx"):
        rx = state["saved_rx"]
        card["saved_rx"] = {
            "rx_id": state.get("saved_rx_id"),
            "od_sph": rx.get("od_sph"), "os_sph": rx.get("os_sph"),
            "pd_mm": rx.get("pd_mm"), "size": state.get("frame_size"),
        }
        card["question"] = (
            f"Using your saved Rx ({state.get('saved_rx_id')}: OD {rx.get('od_sph'):+.2f}, "
            f"OS {rx.get('os_sph'):+.2f}, PD {rx.get('pd_mm')} mm) and "
            f"{state.get('frame_size')} frame size. Please confirm these details "
            "before I lock the cart — reply 'Yes, confirmed'.")
    if pricing_gold and pricing_gold["total_paise"] < total:
        card["question"] += (
            f" Basket A (no Gold) {fmt_inr(total)} vs Basket B (with Gold) "
            f"{fmt_inr(pricing_gold['total_paise'])} — reply 'Basket B' to add "
            "Gold or 'confirm' for Basket A.")
    state["awaiting"] = "confirm"
    state["awaiting_payment"] = payment_status or "UNPAID"
    state["quoted_total_paise"] = total
    state["quoted_use_gold"] = bool(use_gold or state.get("has_active_gold"))
    return card


def _fast_note(card, fast_error):
    err = str(fast_error or "").lower()
    if "403" in err or "401" in err or "auth" in err:
        why = "its access credentials were rejected"
    elif "429" in err or "rate" in err:
        why = "it was rate-limited"
    elif "circuit" in err or "breaker" in err:
        why = "the safety breaker stopped repeated retries"
    elif "timeout" in err or "time" in err:
        why = "it timed out"
    else:
        why = "it is unavailable right now"
    if isinstance(card, dict):
        card["banner"] = (
            f"Fast mode active — the AI language helper didn't answer ({why}), "
            "so this reply came from the deterministic parser + live catalogue "
            "checks. Nothing was guessed or charged; rephrase with the missing "
            "details (e.g. budget, PIN, delivery date, lens type) if needed.")
        card["fast_reason"] = why
    return card


_TURN_KEYS = (
    "pincode", "frame_size", "gender", "material", "frame_type", "shapes",
    "colors", "budget_paise", "budget_any", "deadline_iso", "delivery_flexible",
    "face_shape", "complexion", "blue_cut", "zero_power", "prescription_lens",
    "other_lens", "rx_mode", "rx", "unsupported_lens", "lightweight",
    "use_case", "qty", "wearers", "gold_choice", "payment_status",
    "cod_requested", "selected_sku", "selection_ordinal", "use_context_sku",
    "affirmative", "basket_choice", "add_wearer", "defer_wearer", "edit")
_PARAM_KEYS = (
    "pincode", "frame_size", "gender", "material", "frame_type", "shapes",
    "colors", "budget_paise", "budget_any", "deadline_iso", "delivery_flexible",
    "face_shape", "complexion", "blue_cut", "zero_power", "prescription_lens",
    "other_lens", "rx_mode", "rx", "lightweight", "use_case")


_EXPLORE_CHIPS = [
    {"id": "rectangle", "label": "Rectangle", "text": "show me rectangle frames"},
    {"id": "round", "label": "Round", "text": "show me round frames"},
    {"id": "rimless", "label": "Rimless", "text": "show me rimless frames"},
    {"id": "under_2000", "label": "Under ₹2,000", "text": "show me frames under ₹2,000"},
]


def _semantic_filters(state):
    filters = state.get("search_filters") or {}
    facets = filters.get("facets") if isinstance(filters.get("facets"), dict) else {}
    return bool(filters.get("ontology") or filters.get("continuous_targets")
                or filters.get("explicit_avoids")
                or facets.get("occasions") or facets.get("vibes")
                or facets.get("archetypes"))


_DIFFERENT_RE = re.compile(
    r"\b(different|another|other|something\s+else|more\s+(?:options?|frames?|like\s+(?:this|these))|"
    r"next\s+(?:ones?|options?|frames?))\b", re.I)


def _explore_options(state, trace, stock, limit=8, message="", appearance=None,
                     exclude=None, relax=None):
    rules = skills.load_rules()
    filters = state.get("search_filters") or {}
    semantic = _semantic_filters(state)
    excl = set(exclude or ())
    if semantic:
        cands = skills.semantic_search(
            filters, trace, stock=stock, limit=max(limit * 3, 36),
            appearance=appearance if appearance is not None else state.get("appearance"),
            message=message or "", selected_sku=state.get("selected_sku"), relax=relax)
        if not cands:
            return [], rules
        if excl and [c for c in cands if c["sku_id"] not in excl]:
            cands = [c for c in cands if c["sku_id"] not in excl]
    else:
        search = _search_of(state)
        search["exclude_sunglasses"] = not state.get("wants_sunglasses", False)
        cands = skills.filter_catalog(search, trace, limit=60, stock=stock)
        if not cands:
            return [], rules
        cands = _personal_rank(cands, state)
        if excl and [c for c in cands if c["sku_id"] not in excl]:
            cands = [c for c in cands if c["sku_id"] not in excl]
    lens_type = _lens_for(state)
    prices = skills.price_candidates(cands[:24], lens_type, 1,
                                     state.get("has_active_gold", False), trace)
    pin = skills.get_pin(state.get("pincode")) if state.get("pincode") else None
    budget = state.get("budget_paise")
    out = []
    for row in cands[:24]:
        p = prices.get(row["sku_id"]) or {}
        if p.get("error"):
            continue
        if budget is not None and (p.get("subtotal_paise") or p["total_paise"]) > budget:
            continue
        card = _option_card(row, p, pin, lens_type, rules, state)
        if row.get("explanation"):
            card["explanation"] = row["explanation"]
        if row.get("match_pct") is not None:
            card["match_pct"] = row["match_pct"]
        out.append(card)
        if len(out) >= limit:
            break
    return out, rules


def _explore_semantics(state):
    filters = state.get("search_filters") or {}
    ontology = filters.get("ontology") or {}
    facets = filters.get("facets") if isinstance(filters.get("facets"), dict) else {}
    avoids = list(ontology.get("explicit_avoids") or [])
    for a in filters.get("explicit_avoids") or []:
        if a not in avoids:
            avoids.append(a)
    if not (ontology or facets or avoids or filters.get("continuous_targets")):
        return None
    return style_graph.resolve_ontology({
        "occasion_nodes": ontology.get("occasion_nodes") or facets.get("occasions") or [],
        "vibe_nodes": ontology.get("vibe_nodes") or facets.get("vibes") or [],
        "archetype_nodes": ontology.get("archetype_nodes") or facets.get("archetypes") or [],
        "functional_nodes": ontology.get("functional_nodes") or [],
    }, avoids)


def _explore_card(state, trace, stock, message=None, reply_summary=None):
    exclude = None
    if message and _DIFFERENT_RE.search(message):
        prev = {o.get("sku_id") for o in (state.get("last_options") or [])
                if o.get("sku_id")}
        exclude = prev | set(state.get("explore_exclude") or ())
        if not exclude:
            exclude = None
    relax: dict = {}
    options, _rules = _explore_options(state, trace, stock, limit=10,
                                       message=message or "", exclude=exclude,
                                       relax=relax)
    dropped = list(relax.get("dropped") or [])
    if exclude is not None:
        state["explore_exclude"] = sorted(exclude | {o["sku_id"] for o in options})
    else:
        state.pop("explore_exclude", None)
    state["last_options"] = options
    state["awaiting"] = None
    state["pending_missing"] = []
    state.pop("pending_sku", None)
    state["basket"] = []
    filters = state.get("search_filters") or {}
    applied = {k: v for k, v in filters.items() if v not in (None, [], {})}
    vec = _explore_semantics(state)
    top = []
    for idx, o in enumerate(options):
        top.append({
            "sku_id": o["sku_id"],
            "title": o["title"],
            "image": o.get("image_url") or f"/frames/{o['sku_id']}.webp",
            "price_paise": o.get("total_paise"),
            "match_pct": o.get("match_pct") or max(55, 92 - idx * 3),
            "shape": o.get("shape"),
            "color": o.get("color"),
            "explanation": o.get("explanation") or " · ".join(x for x in (
                f"{str(o.get('frame_shape') or '').title()} shape".strip(),
                "In stock" if o.get("atp_qty") else "Limited stock",
            ) if x),
        })
    bits = []
    if applied.get("frame_shape"):
        bits.append(" + ".join(s.title() for s in applied["frame_shape"]))
    if applied.get("frame_color"):
        bits.append(" + ".join(c.title() for c in applied["frame_color"]))
    label = (" ".join(bits) + " frames") if bits else "frames"
    facets_now = filters.get("facets") if isinstance(filters.get("facets"), dict) else {}
    ont_now = filters.get("ontology") if isinstance(filters.get("ontology"), dict) else {}
    has_semantic = bool(
        facets_now.get("occasions") or facets_now.get("vibes")
        or facets_now.get("archetypes") or ont_now.get("occasion_nodes")
        or ont_now.get("vibe_nodes") or ont_now.get("archetype_nodes"))
    summary = (reply_summary if (reply_summary and has_semantic)
               else ((vec or {}).get("reason_summary") if vec else None))
    question = (
        f"Here are {label} to browse"
        + (f" ({len(options)} shown)." if options else ".")
        + " Pick one on the Mirror or tap a chip to narrow — ask about "
          "delivery or price any time."
    ) if options else (
        "No frames match those filters right now — try a different shape, "
        "colour or budget."
    )
    if dropped and options:
        question = (
            f"No frame matched every filter, so I relaxed the "
            f"{', '.join(dropped)} filter. {question}"
        )
    if summary:
        question = f"{summary}. {question}"
    lens_suggestions = (vec or {}).get("lens_suggestions") or []
    lens_suggestion = lens_suggestions[0] if lens_suggestions else None
    return {
        "type": "explore",
        "question": question,
        "semantic_summary": summary,
        "lens_suggestion": lens_suggestion,
        "suggested_lens_addon": (vec or {}).get("suggested_lens_addon"),
        "options": options,
        "count": len(options),
        "relaxed": dropped,
        "top_10_skus": top,
        "suggested_sku_id": top[0]["sku_id"] if top else None,
        "applied_filters": applied,
        "chips": _EXPLORE_CHIPS,
        "actions": [{"id": "keep_exploring", "label": "Keep browsing"}],
        "locked": _active_constraints(state),
    }


def _delivery_answer_card(state, trace, stock):
    sku = state.get("selected_sku")
    row = db.one("select sku_id, title, price_paise, image_url, brand, frame_color, "
                 "frame_shape, frame_size, frame_material, rating "
                 "from catalog where sku_id = %s", [sku])
    if not row:
        return None
    city = state.get("delivery_city")
    pin_code = state.get("pincode")
    pin = skills.get_pin(pin_code)
    rules = skills.load_rules()
    lens_type = _lens_for(state)
    atp = int((stock or {}).get(sku) or 0)
    prices = skills.price_candidates(
        [{**row, "atp_qty": atp or 1}], lens_type, 1,
        bool(state.get("has_active_gold")), trace)
    p = prices.get(sku) or {}
    lens_line = next((i for i in p.get("items", []) if i["sku_id"] == sku), {})
    lens_label = _lens_label(lens_type, rules)
    min_days = pin["min_days"] if pin and pin.get("serviceable") else None
    max_days = pin["max_days"] if pin and pin.get("serviceable") else None
    eta_label = None
    if max_days is not None:
        earliest = date.today() + timedelta(days=min_days)
        latest = date.today() + timedelta(days=max_days)
        eta_label = f"{earliest.strftime('%d %b')}–{latest.strftime('%d %b')}"
    in_stock = atp > 0
    total = p.get("total_paise") or row["price_paise"]
    discount = int(p.get("discount_paise") or 0)
    offer_codes = p.get("applied_offers") or []
    place = f" ({city})" if city else ""
    if in_stock:
        math_line = (f"Frame {fmt_inr(row['price_paise'])} + {lens_label} "
                     f"{fmt_inr(lens_line.get('lens_paise', 0))}")
        if discount:
            math_line += f" − Offer {fmt_inr(discount)}"
        math_line += f" = {fmt_inr(total)}"
        q = (f"Yes — we deliver to PIN {pin_code}{place}. {row['title']} is in stock "
             f"({atp} available). {math_line}"
             + (f", delivery {eta_label}." if eta_label else "."))
    else:
        q = (f"We deliver to PIN {pin_code}{place}, but {row['title']} is out of "
             "stock there right now. Pick another frame on the Mirror or ask me "
             "for in-stock alternatives.")
    state["delivery_answer"] = {"sku_id": sku, "pincode": pin_code,
                                "in_stock": in_stock, "eta_label": eta_label}
    remaining = _missing_fields(state) if in_stock else []
    if remaining:
        state["awaiting"] = "details"
        state["pending_sku"] = sku
        state["pending_missing"] = [k for k, _ in remaining]
    else:
        state["awaiting"] = None
        state["pending_missing"] = []
    return {
        "type": "delivery",
        "question": q,
        "sku_id": sku,
        "title": row["title"],
        "image_url": row.get("image_url"),
        "pincode": pin_code,
        "city": city,
        "serviceable": True,
        "in_stock": in_stock,
        "stock_qty": atp,
        "eta_label": eta_label,
        "eta_min_days": min_days,
        "eta_max_days": max_days,
        "frame_paise": row["price_paise"],
        "lens_paise": lens_line.get("lens_paise", 0),
        "lens_label": lens_label,
        "offer_paise": discount,
        "offer_codes": offer_codes,
        "total_paise": total if in_stock else row["price_paise"],
        "total_label": fmt_inr(total) if in_stock else fmt_inr(row["price_paise"]),
        "locked": _active_constraints(state),
        "actions": [
            {"id": "keep_exploring", "label": "Keep Exploring"},
            {"id": "add_rx_order", "label": "Add Rx & Order"},
        ],
    }


_CARD_TYPE_BY_TYPE = {
    "options": "verified_matches",
    "clarify": "missing_info",
    "no_match": "recovery",
    "recover": "recovery",
    "eta_block": "recovery",
    "price_changed": "recovery",
    "order": "order_confirmed",
    "delivery": "delivery_answer",
    "explore": "explore",
    "dna": "verified_matches",
    "confirm": "confirm",
}


def _decorate_card(card):
    if not isinstance(card, dict):
        return card
    t = card.get("type")
    if not card.get("card_type"):
        card["card_type"] = _CARD_TYPE_BY_TYPE.get(t, t or "explore")
    if t == "clarify" and not card.get("missing"):
        card["card_type"] = "explore"
    if t == "confirm":
        card.setdefault("actions", [
            {"id": "pay_online", "label": "Pay Online", "payment": "PAID"},
            {"id": "cod", "label": "Cash on Delivery", "payment": "COD"},
        ])
    if t == "no_match":
        card.setdefault("actions", [{"id": "keep_exploring",
                                     "label": "Keep exploring"}])
    if t == "order":
        card.setdefault("actions", [
            {"id": "view_details", "label": "View findings"},
            {"id": "keep_exploring", "label": "Keep exploring"},
        ])
    return card


_DELIVERY_Q_RE = re.compile(
    r"\b(?:will|would|do|does|can|could)\b[^.?!]{0,50}\b(?:deliver(?:ed|y)?|ship(?:ped)?)\b"
    r"|\b(?:deliver|delivery|ship)\s+to\s+[A-Za-z]"
    r"|\b(?:is|are)\s+(?:this|it|that|the\s+frame)\b[^.?!]{0,30}\b(?:in\s+stock|available)\b",
    re.I)
_CITY_RE = re.compile(r"\b(?:to|in|at)\s+([A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})?)\b")
_NOT_CITY = {"the", "this", "that", "stock", "mumbai?", "today", "tomorrow",
             "friday", "saturday", "sunday", "monday", "tuesday", "wednesday",
             "thursday", "my", "your", "home", "office", "me", "us"}
_BROWSE_RE = re.compile(
    r"\b(?:browse|explore|show\s+me|let\s+me\s+see|what(?:'s| is)?\s+(?:available|in\s+stock|new|popular)"
    r"|see\s+(?:some|the|more)\s+frames|any\s+frames|some\s+frames\s*$)\b", re.I)


def _parse_city(message):
    for m in _CITY_RE.finditer(message or ""):
        cand = m.group(1).strip()
        if cand.lower() not in _NOT_CITY:
            return cand
    return None


def _parse_delivery_question(message):
    msg = message or ""
    if not _DELIVERY_Q_RE.search(msg):
        return None
    kind = "stock" if re.search(r"\bin\s+stock\b|\bavailable\b", msg, re.I) else "delivery"
    return {"city": _parse_city(msg), "kind": kind}


def chat_turn(message, session_id=None, customer_id=None, *, allow_llm=True,
              force_llm_fail=None, idempotency_key=None, today=None,
              stage_sink=None, context=None):
    today = today or date.today()
    t0 = time.perf_counter()
    sid, prev_customer, state, stock = _get_session(session_id)
    state["session_id"] = sid
    _bind_customer(state, customer_id or prev_customer)
    if context is not None:
        _apply_context(state, context)
    elif state.get("mirror_context"):
        _apply_context(state, state.get("mirror_context"))
    if state.get("pincode"):
        stock = _stock_snapshot(state.get("pincode"))
    trace = Trace(session_id=sid)
    if stage_sink:
        orig = trace.stage

        def stage(name, label):
            orig(name, label)
            stage_sink({"stage": name, "label": label})
        trace.stage = stage
    fast_error = None
    plan_holder = {"plan": None}

    def finish(reply_type, card, extra=None):
        if fast_error and isinstance(card, dict):
            _fast_note(card, fast_error)
        card = _decorate_card(card)
        if isinstance(card, dict):
            card.setdefault("ui_state", card.get("card_type"))
        usage = dict(state.get("usage") or {})
        usage["llm_calls"] = int(usage.get("llm_calls") or 0) + int(trace.llm_calls)
        usage["llm_cost_paise"] = int(usage.get("llm_cost_paise") or 0) + int(trace.cost_paise)
        state["usage"] = usage
        state.setdefault("history", []).append(
            {"user": message[:400], "type": reply_type, "at": today.isoformat()})
        try:
            _persist(sid, state, trace.rows)
            trace.rows = []
        except Exception:
            try:
                _persist(sid, state)
            except Exception:
                pass
            trace.flush()
        active_constraints = _active_constraints(state)
        out = {"session_id": sid, "type": reply_type, "card": card,
               "message": card.get("question") if isinstance(card, dict) else "",
               "active_constraints": active_constraints,
               "suggested_sku_id": _suggested_sku(card, state),
               "stage_labels": trace.stages,
               "llm": {"calls": trace.llm_calls, "tokens": trace.tokens,
                       "cost_paise": trace.cost_paise},
               "usage": _usage_out(usage),
               "latency_ms": int((time.perf_counter() - t0) * 1000),
               "fast_mode": bool(fast_error)}
        if plan_holder["plan"] is not None:
            out["turn_plan"] = plan_holder["plan"].model_dump()
        if extra:
            out.update(extra)
        return out

    # Double-click / duplicate confirm after a completed order replays the
    # same receipt instead of building a second order.
    if (not idempotency_key and state.get("last_order")
            and not state.get("basket")):
        low = (message or "").strip().lower()
        if (len(low) <= 60
                and re.match(r"^(confirm|yes|ok|pay|place|proceed)\b", low)
                and not re.search(r"\b(frame|sku|another|new|second|gift)\b", low)):
            prior = (state.get("last_order") or {}).get("card")
            if isinstance(prior, dict):
                card = dict(prior)
                card["idempotent_replay"] = True
                card["question"] = "Order already confirmed — no duplicate charge."
                trace.add(6, "cart_commit_tx", {"duplicate_confirm": True},
                          {"status": "COMMITTED", "idempotent_replay": True}, 0,
                          guard_verdict="PASS")
                return finish("order", card)

    # 1. Security scan before any DB/LLM/tool work on user content
    scan = guard.scan_message(message, state.get("customer_id"))
    trace.add(0, "security_scan", {"message": message[:300]},
              {"verdict": scan["verdict"] or "ALLOW", "reasons": scan["reasons"]},
              0, guard_verdict=scan["verdict"] or "PASS")
    if not scan["allowed"]:
        card = {"type": "security_blocked", "verdict": scan["verdict"],
                "question": scan["message"], "reasons": scan["reasons"],
                "forged_codes": scan.get("forged_codes", [])}
        if scan.get("forged_codes"):
            card["offer_check"] = [
                {"code": c, "valid": False, "discount_paise": 0,
                 "gold_fee_paise": guard.DEFAULT_GOLD_FEE_PAISE}
                for c in scan["forged_codes"]]
            card["question"] = (scan["message"] + " Invalid code"
                                + ("s" if len(scan["forged_codes"]) > 1 else "")
                                + " not applied: "
                                + ", ".join(scan["forged_codes"])
                                + f". Gold membership fee remains "
                                + fmt_inr(guard.DEFAULT_GOLD_FEE_PAISE)
                                + "; discount on that code is ₹0.")
        return finish("security_blocked", card, extra={"guard": scan})

    # 2. Idempotent replay (double-click / retry with same key)
    if idempotency_key:
        row = db.one("select * from carts where idempotency_key = %s",
                     [idempotency_key])
        if row:
            total = row["final_payable_paise"] or row["total_paise"]
            prior = (state.get("last_order") or {}).get("card")
            if isinstance(prior, dict) and str(prior.get("cart_id")) == str(row["cart_id"]):
                card = dict(prior)
            else:
                card = {"type": "order", "cart_id": str(row["cart_id"])}
            card.update({
                "payment_status": row["payment_status"],
                "payment_label": ("Cash on delivery"
                                  if row["payment_status"] == "COD_CONFIRMED"
                                  else "Paid online (demo)"
                                  if row["payment_status"] == "PAID_DEMO"
                                  else "Unpaid"),
                "total_paise": total, "final_payable_paise": total,
                "total_label": fmt_inr(total),
                "gold_added": row["gold_added"],
                "idempotent_replay": True,
                "question": "Order already confirmed — your cart is saved once; no duplicate charge.",
            })
            trace.add(6, "cart_commit_tx", {"idempotency_key": idempotency_key},
                      {"status": "COMMITTED", "idempotent_replay": True}, 0,
                      guard_verdict="PASS")
            return finish("order", card)

    # 3. Intent compile: deterministic, LLM only if ambiguous
    prior_cost = int(state.get("llm_cost_paise") or 0)
    q_low = (message or "").strip().lower()
    allow_llm_turn = allow_llm and not (
        state.get("awaiting") == "details" and len(q_low) <= 30
        and not re.search(r"stylish|sporty|trendy|fashion|cool|wedding|shaadi|"
                          r"party|gift|office|prescri", q_low))
    turn_context = {
        "awaiting": state.get("awaiting"),
        "selected_sku": state.get("selected_sku"),
        "search_filters": state.get("search_filters") or {},
        "user_facts": state.get("user_facts") or {},
        "appearance": state.get("appearance") or {},
        "last_act": state.get("last_act"),
    }
    slots, llm_meta = skills.skill_intent_compile(
        message, trace, session_cost_paise=prior_cost,
        force_llm_fail=force_llm_fail, allow_llm=allow_llm_turn, today=today,
        session_id=sid, context=turn_context)
    llm_turn = slots.pop("llm_turn", None)
    if slots.get("use_context_sku") and not slots.get("selected_sku"):
        mirror_ctx = state.get("mirror_context") or {}
        mirrored_sku = (
            (context.get("selected_sku") if isinstance(context, dict) else None)
            or mirror_ctx.get("selected_sku")
            or state.get("selected_sku")
        )
        if mirrored_sku:
            mirrored_sku = str(mirrored_sku)
            slots["selected_sku"] = mirrored_sku
            state["selected_sku"] = mirrored_sku
            state["selected_sku_source"] = "mirror"
        else:
            return finish("clarify", {
                "type": "clarify",
                "question": ("I don't have a frame selected from the Mirror yet — "
                             "pick one there, or tell me a SKU or option number."),
                "missing": ["selected_sku"], "ask": "selected_sku",
                "locked": _active_constraints(state)})
    # 3b. Typed intent layer: slots -> TurnPlan -> pure state reducer.
    plan = models.compile_plan(message, slots, state, today=today,
                               llm_turn=llm_turn)
    plan_holder["plan"] = plan
    pre_confirm_snapshot = (
        copy.deepcopy(state)
        if state.get("awaiting") == "confirm" and state.get("basket") else None)
    state = models.reduce_state(state, plan)
    if slots.get("selected_sku") and not slots.get("use_context_sku"):
        state["selected_sku_source"] = "chat"
    state["last_act"] = plan.act
    if plan.act == "CANCEL" and (
            state.get("pending_sku") or state.get("basket")
            or state.get("awaiting") in ("details", "confirm")):
        state.pop("pending_sku", None)
        state["awaiting"] = None
        state["pending_missing"] = []
        state["basket"] = []
        return finish("clarify", {
            "type": "clarify",
            "question": ("Cancelled — nothing was ordered. "
                         "Your picks are still on the Mirror."),
            "ui_state": "clarify",
        })
    delivery_q = _parse_delivery_question(message)
    pure_browse = (
        plan.act in ("BROWSE", "REFINE_DELTA")
        and "style_deltas" not in plan.search_patch
        and not slots.get("dna_delta")
        and not slots.get("affirmative")
        and not slots.get("selected_sku")
        and not slots.get("selection_ordinal")
        and not state.get("basket")
        and not state.get("awaiting")
    )
    browse_req = pure_browse and (
        bool(plan.search_patch)
        or bool(_BROWSE_RE.search(message or ""))
        or plan.scope_op == "CLEAR_FILTER"
        or _semantic_filters(state)
    )
    if delivery_q and state.get("selected_sku"):
        state["delivery_check"] = delivery_q.get("kind") or "delivery"
        if delivery_q.get("city"):
            state["delivery_city"] = delivery_q["city"]
    elif state.get("delivery_check") and not state.get("pincode") and not slots.get("dna_delta"):
        city_only = _parse_city(message)
        if city_only:
            state["delivery_city"] = city_only
    if slots.get("dna_delta"):
        for _k in ("budget_paise", "budget_any", "deadline_iso", "frame_size"):
            if slots.get(_k):
                state[_k] = slots[_k]
        if slots.get("deadline_label"):
            state["deadline_label"] = slots["deadline_label"]
        if slots.get("max_eta_days"):
            state["max_eta_days"] = slots["max_eta_days"]
        if slots.get("pincode"):
            state["pincode"] = slots["pincode"]
        if slots.get("colors"):
            state["colors"] = slots["colors"]
        if slots.get("shapes"):
            state["shapes"] = slots["shapes"]
        if slots.get("frame_type"):
            state["frame_type"] = slots["frame_type"]
    if slots.get("dna_delta"):
        ref_sku = (slots.get("selected_sku") or state.get("selected_sku")
                   or ((state.get("mirror_context") or {}).get("selected_sku")))
        if not ref_sku:
            return finish("clarify", {
                "type": "clarify",
                "question": ("Pick a frame on the Mirror first (or name the SKU), then "
                             "tell me how to nudge it — e.g. thinner rims, more rounded, "
                             "more transparent or slightly smaller."),
                "missing": ["selected_sku"], "ask": "selected_sku",
                "dna_delta": slots["dna_delta"],
                "locked": _active_constraints(state)})
        dna = skills.dna_rerank(
            ref_sku, slots["dna_delta"], trace,
            pincode=state.get("pincode"),
            filters={
                "colors": state.get("colors") or [],
                "shapes": state.get("shapes") or [],
                "frame_type": state.get("frame_type"),
                "gender": state.get("gender"),
                "material": state.get("material"),
                "budget_paise": state.get("budget_paise"),
            },
        )
        if dna.get("error"):
            return finish("clarify", {
                "type": "clarify",
                "question": (f"I couldn't find the worn frame {ref_sku} in the catalogue — "
                             "pick another frame on the Mirror and try the nudge again."),
                "missing": ["selected_sku"], "ask": "selected_sku",
                "dna_delta": slots["dna_delta"],
                "locked": _active_constraints(state)})
        state["awaiting"] = None
        state["pending_missing"] = []
        state.pop("pending_sku", None)
        state["basket"] = []
        top = dna["top_10_skus"]
        labels = [d["label"] for d in dna["deltas"]]
        for color in (state.get("colors") or []):
            lbl = f"{str(color).title()} colour"
            if lbl.lower() not in {x.lower() for x in labels}:
                labels.append(lbl)
        nudge_text = " + ".join(labels) if labels else "FrameDNA nudge"
        if not top:
            card = {
                "type": "no_match",
                "reason": "no_dna_matches",
                "question": (f"No in-stock frames match {nudge_text} from {ref_sku}. "
                             "Try relaxing the colour or asking for a gentler change — "
                             "your current picks are unchanged."),
                "reference_sku": ref_sku,
                "dna_deltas": dna["deltas"],
                "nudge_labels": labels,
                "top_10_skus": [],
                "suggested_sku_id": None,
                "locked": _active_constraints(state),
            }
            return finish("no_match", card, extra={"top_10_skus": []})
        top_sku = top[0]["sku_id"]
        state["selected_sku"] = top_sku
        state["selected_sku_source"] = "mirror"
        mirror_ctx = state.get("mirror_context")
        if not isinstance(mirror_ctx, dict):
            mirror_ctx = {}
            state["mirror_context"] = mirror_ctx
        mirror_ctx["selected_sku"] = top_sku
        if isinstance(state.get("user_facts"), dict):
            state["user_facts"]["selected_sku"] = top_sku
        state["last_dna"] = {
            "reference_sku": ref_sku, "selected_sku": top_sku,
            "deltas": dna["deltas"], "top_skus": [r["sku_id"] for r in top],
        }
        card = {
            "type": "dna",
            "question": (f"Top {len(top)} in-stock matches for {nudge_text}, "
                         f"based on {ref_sku}."),
            "reference_sku": ref_sku,
            "reference": dna.get("reference"),
            "deltas": dna["deltas"],
            "nudge_labels": labels,
            "strict_geometry": bool(dna.get("strict_geometry")),
            "in_stock_candidates": dna.get("in_stock_candidates"),
            "top_10_skus": top,
            "suggested_sku_id": top_sku,
            "locked": _active_constraints(state),
        }
        return finish("dna", card, extra={
            "top_10_skus": top,
            "dna_deltas": dna["deltas"],
            "reference_sku": ref_sku,
        })
    if llm_meta and llm_meta.get("cost_paise"):
        state["llm_cost_paise"] = prior_cost + int(llm_meta["cost_paise"])
    if slots.get("fast_mode"):
        fast_error = (llm_meta or {}).get("error") or "unavailable"
    if state.get("awaiting") == "details" \
            and (state.get("pending_missing") or [None])[0] == "budget" \
            and not any(slots.get(k) for k in _TURN_KEYS) \
            and re.fullmatch(r"\s*(?:₹|rs\.?|inr)?\s*(\d{2,6})\s*",
                             message or "", re.I):
        slots["budget_paise"] = int(re.search(r"\d+", message).group()) * 100

    prev_awaiting = state.get("awaiting")
    pending_flow = bool(prev_awaiting or state.get("basket"))
    contributes = any(slots.get(k) for k in _TURN_KEYS)

    # 3b. While a conversation is in progress, any unrelated question is
    # answered only after the current order is finished — unless the message
    # is a malformed answer to the question we're on, which stays on it.
    if pending_flow and not contributes and not browse_req \
            and not delivery_q and not (state.get("delivery_check") and _parse_city(message)) \
            and not _format_error_intro(state, slots, message):
        note = ("I'll answer your offers question right after we finish this."
                if (slots.get("offers_question") or slots.get("gold_question"))
                else "Then I'll come straight back to what you asked.")
        return finish("clarify", _interruption_card(state, note))

    # 3c. Idle offers / Gold question is answered from the live offers table.
    if (slots.get("offers_question") or slots.get("gold_question")) \
            and not pending_flow:
        if not (slots.get("gold_question") and not _missing_fields(state)):
            return finish("offers", _offers_card(state, trace))

    # 3d. Unsupported lens type request -> say plainly it is not in stock.
    if slots.get("unsupported_lens"):
        return finish("no_match", _unsupported_lens_card(slots["unsupported_lens"]))

    # 3e. "Change it" without a value -> ask which detail to change.
    param_changed = any(slots.get(k) for k in _PARAM_KEYS)
    if slots.get("edit") and not param_changed and not slots.get("affirmative") \
            and not slots.get("selected_sku") and not slots.get("selection_ordinal") \
            and not slots.get("unsupported_lens"):
        state["basket"] = []
        state["last_options"] = []
        state["awaiting"] = None
        return finish("clarify", {
            "type": "clarify",
            "question": ("Sure — tell me what to change: frame type/shape, colour, "
                         "lens type or prescription, budget, delivery date or PIN "
                         "code. Your other details stay as they are."),
            "missing": ["edit"],
            "locked": {k: state.get(k) for k in
                       ("pincode", "frame_size", "frame_type", "shapes", "colors",
                        "budget_paise", "budget_any", "deadline_iso",
                        "delivery_flexible", "face_shape", "complexion")
                       if state.get(k) not in (None, False)},
        })

    # 4. Merge durable slots into session state (edits override old values)
    # (PIN serviceability is checked right after the merge, below.)
    confirm_edit = bool(
        pre_confirm_snapshot is not None and param_changed
        and not slots.get("affirmative") and not slots.get("selected_sku")
        and not slots.get("selection_ordinal")
        and plan.act in ("ORDER", "CONFIRM")
        and not slots.get("shapes") and not slots.get("colors")
        and not slots.get("dna_delta"))
    if not slots.get("affirmative") and not slots.get("selected_sku") \
            and not slots.get("selection_ordinal") and not confirm_edit:
        if param_changed and (state.get("basket") or state.get("awaiting") in
                              ("confirm", "options")):
            state["basket"] = []
            state["last_options"] = []
            state["awaiting"] = None
            state.pop("quoted_total_paise", None)
            state.pop("quoted_use_gold", None)
    for key in ("pincode", "frame_size", "gender", "material", "frame_type",
                "face_shape", "complexion"):
        if slots.get(key):
            state[key] = slots[key]
    if slots.get("shapes"):
        state["shapes"] = slots["shapes"]
    if slots.get("colors"):
        state["colors"] = slots["colors"]
    if slots.get("budget_paise"):
        state["budget_paise"] = slots["budget_paise"]
        state["budget_any"] = False
    if slots.get("budget_any"):
        state["budget_any"] = True
        state.pop("budget_paise", None)
    if slots.get("deadline_iso"):
        state["deadline_iso"] = slots["deadline_iso"]
        state["deadline_label"] = slots.get("deadline_label")
        state["max_eta_days"] = slots.get("max_eta_days")
        state["delivery_flexible"] = False
    if slots.get("delivery_flexible"):
        state["delivery_flexible"] = True
        state.pop("deadline_iso", None)
        state.pop("deadline_label", None)
        state.pop("max_eta_days", None)
    if slots.get("blue_cut"):
        state["blue_cut"] = True
    if slots.get("zero_power"):
        state["zero_power"] = True
        state.pop("rx_mode", None)
        state.pop("rx", None)
        state.pop("prescription_lens", None)
    if slots.get("prescription_lens"):
        state["prescription_lens"] = slots["prescription_lens"]
        state["zero_power"] = False
        if state.get("rx_mode") != "saved_rx":
            state["rx_mode"] = "new_rx"
    if slots.get("other_lens"):
        state["other_lens"] = slots["other_lens"]
        state["zero_power"] = False
    if slots.get("rx_mode"):
        state["rx_mode"] = slots["rx_mode"]
        if slots["rx_mode"] == "new_rx":
            state["zero_power"] = False
    if slots.get("rx"):
        new_rx = slots["rx"]
        full_new = (new_rx.get("od_sph") is not None
                    and new_rx.get("os_sph") is not None)
        if state.get("rx_mode") == "new_rx" and isinstance(state.get("rx"), dict) \
                and not full_new:
            merged = dict(state["rx"])
            for k, v in new_rx.items():
                if v is not None:
                    merged[k] = v
            state["rx"] = merged
        else:
            state["rx"] = new_rx
        state["rx_mode"] = "new_rx"
        state["zero_power"] = False
        if state.get("is_guest"):
            state.pop("saved_rx", None)
        state["rx_notes"] = slots.get("rx_notes", [])
    if slots.get("lightweight"):
        state["lightweight"] = True
    if slots.get("use_case"):
        state["use_case"] = slots["use_case"]
    if slots.get("qty"):
        state["qty"] = slots["qty"]
    if slots.get("wearers"):
        state["wearers"] = slots["wearers"]
    if slots.get("gold_choice"):
        state["gold_choice"] = slots["gold_choice"]
    if slots.get("payment_status"):
        state["payment_status"] = slots["payment_status"]
    if slots.get("cod_requested"):
        state["cod_requested"] = True
    if re.search(r"sunglass", message, re.I):
        state["wants_sunglasses"] = True
    if state.get("use_case") == "sports":
        state["lightweight"] = True

    # Track fields the user set explicitly in chat so Mirror context never
    # overwrites their choices on later turns.
    explicit = set(state.get("explicit_fields") or [])
    if (slots.get("selected_sku") and not slots.get("use_context_sku")) \
            or slots.get("selection_ordinal"):
        explicit.add("selected_sku")
    if slots.get("rx") or slots.get("rx_mode") or slots.get("zero_power") \
            or slots.get("prescription_lens"):
        explicit.update(("rx", "rx_mode", "zero_power"))
    for key in ("pincode", "frame_size", "face_shape", "complexion",
                "frame_type", "shapes", "colors"):
        if slots.get(key):
            explicit.add(key)
    state["explicit_fields"] = sorted(explicit)

    # 3b. Shopping bag: typed cart ops over sessions.state["cart"]. Checkout
    # hands the bag off to the regular confirm/commit flow with per-line lens
    # and prescription, then clears the bag once the order commits.
    if state.get("pending_cart_line"):
        line = next((ln for ln in cart.items(state)
                     if ln.get("id") == state["pending_cart_line"]), None)
        if line is not None and slots.get("rx"):
            rxv = state.get("rx")
            if rxv is None and state.get("rx_mode") == "saved_rx":
                rxv = state.get("saved_rx")
            if rxv is not None:
                line["rx"] = rxv
                line["rx_mode"] = ("saved_rx"
                                   if state.get("rx_mode") == "saved_rx"
                                   else "new_rx")
            state.pop("pending_cart_line", None)
        elif line is not None and not plan.cart_op:
            lens = cart.lens_from_text(message) or slots.get("lens_type")
            if lens:
                line["lens_type"] = lens
                if re.search(r"\b(both|all|same|each)\b", (message or "").lower()):
                    for other in cart.items(state):
                        if other is not line and not other.get("lens_type"):
                            other["lens_type"] = lens
                state.pop("pending_cart_line", None)
    if plan.act == "CART" or (
            state.get("cart_checkout") and not plan.cart_op
            and state.get("awaiting") == "details"):
        if not plan.cart_op:
            plan.cart_op = "checkout"
        kind, card = _handle_cart(state, plan, slots, trace, message, today)
        return finish(kind, card)

    # 4-edit. Confirm-stage field edit with atomic rollback: apply only the
    # edited field, reprice the same basket, and restore the whole snapshot if
    # the new value is invalid/unserviceable so the order is never half-edited.
    if confirm_edit and pre_confirm_snapshot is not None:
        edited = [k for k in _PARAM_KEYS if slots.get(k)]
        rollback = None
        if "pincode" in edited and state.get("pincode") \
                and not _pin_ok(state.get("pincode")):
            rollback = (f"PIN {state.get('pincode')} isn't serviceable, so I kept "
                        f"your earlier PIN {pre_confirm_snapshot.get('pincode')}.")
        if rollback is None and any(
                k in edited for k in ("rx", "rx_mode", "prescription_lens",
                                      "other_lens", "zero_power")):
            issues = _rx_format_issues(state)
            if issues or (state.get("rx_mode") in ("new_rx", "PRESCRIPTION")
                          and not state.get("rx")):
                detail = str(issues[0][1]) if issues else \
                    "the full prescription is needed"
                rollback = ("That prescription or lens couldn't be applied ("
                            + detail + "), so I kept your earlier "
                            "prescription and lens.")
        if rollback is None and state.get("deadline_iso") \
                and state.get("max_eta_days") is not None:
            pin_row = skills.get_pin(state.get("pincode")) \
                if state.get("pincode") else None
            min_days = int((pin_row or {}).get("min_days") or 0)
            if min_days and int(state["max_eta_days"]) < min_days:
                label = state.get("deadline_label") or state.get("deadline_iso")
                rollback = (f"{label} can't be met at PIN {state.get('pincode')} "
                            f"(minimum delivery is {min_days} days), so I kept "
                            "the earlier delivery.")
        if rollback is None and state.get("pincode"):
            stock = _stock_snapshot(state["pincode"])
            state["_stock_pincode"] = state["pincode"]
        if rollback:
            card = _edit_rollback(state, pre_confirm_snapshot, trace, rollback)
            return finish(card["type"], card)
        opts = {o["sku_id"]: o for o in (state.get("last_options") or [])}
        rebuilt = []
        for b in state.get("basket") or []:
            wearer = next((w for w in state.get("wearers", [])
                           if w["id"] == b.get("wearer_id")), None)
            o = dict(opts.get(b["sku_id"]) or {
                "sku_id": b["sku_id"], "title": b.get("title") or b["sku_id"],
                "frame_paise": b.get("frame_paise") or 0,
                "lens_type": b.get("lens_type") or "ZERO_POWER"})
            o["lens_type"] = _lens_for(state, wearer) if wearer \
                else _lens_for(state)
            rebuilt.append((o, wearer))
        if rebuilt:
            state["basket"] = _build_basket(state, rebuilt)
        state["awaiting"] = "confirm"
        card = _confirm_card(state, trace, state.get("payment_status"))
        if card.get("type") == "confirm":
            note = _describe_confirm_edit(state, edited)
            card["edit_note"] = note
            card["question"] = "Updated — " + note + " " + (card.get("question") or "")
        return finish(card["type"], card)

    # The worn / selected frame already carries its frame type (rim style), so
    # never ask the user for it again while ordering that product.
    if state.get("selected_sku") and not state.get("frame_type") \
            and not state.get("shapes"):
        if not state.get("_product_frame_type"):
            row = db.one("select frame_type from catalog where sku_id = %s",
                         [state["selected_sku"]])
            if row and row.get("frame_type"):
                state["_product_frame_type"] = row["frame_type"]
    else:
        state.pop("_product_frame_type", None)

    # Re-scope stock to the zone store when the PIN is newly known/changed.
    if state.get("pincode") and state.get("_stock_pincode") != state.get("pincode"):
        stock = _stock_snapshot(state["pincode"])
        state["_stock_pincode"] = state["pincode"]

    # 4a. PIN serviceability gate: say it the moment a PIN is given — never
    # after making the user fill every other detail, and never quote, confirm,
    # or offer payment for a PIN we don't deliver to.
    if state.get("pincode") and not _pin_ok(state.get("pincode")):
        bad_pin = state.pop("pincode")
        state["basket"] = []
        state["last_options"] = []
        state["awaiting"] = "details"
        state["pending_missing"] = ["pincode"]
        card = _pin_unserviceable_card(bad_pin)
        card["missing"] = ["pincode"]
        card["field"] = "pincode"
        card["locked"] = _active_constraints(state)
        return finish("clarify", card)

    # 4a-bis. Unified delivery / stock question about the worn Mirror frame:
    # ask only for the PIN when missing, otherwise answer straight away.
    if state.get("delivery_check") and state.get("selected_sku"):
        if not state.get("pincode"):
            state["awaiting"] = "details"
            state["pending_missing"] = ["pincode"]
            city = state.get("delivery_city")
            sku = state["selected_sku"]
            row = db.one("select title from catalog where sku_id = %s", [sku])
            title = row["title"] if row else sku
            place = f" in {city}" if city else ""
            card = {
                "type": "clarify",
                "question": (f"Quick delivery check for {title} — what's your "
                             f"6-digit delivery PIN{place}?"),
                "missing": ["pincode"],
                "ask": "pincode",
                "failing_field": "pincode",
                "fields": _batch_fields([("pincode",
                                          _MISSING_LABELS.get("pincode", "6-digit PIN"))]),
                "next_intent": "delivery_check",
                "locked": {**_active_constraints(state), "sku_id": sku, "city": city},
            }
            return finish("clarify", card)
        card = _delivery_answer_card(state, trace, stock)
        state.pop("delivery_check", None)
        if card:
            return finish("delivery", card)

    options = state.get("last_options") or []
    wearer_ctx = state.get("wearers") or []
    # 4b. Prescription gate: ask again if format is incomplete; if format is
    # valid but the power/axis is outside our lens range, say such lens is not
    # present instead of guessing or showing a raw error.
    rx_issues = _rx_format_issues(state)
    unavailable = [h for k, h in rx_issues if k == "lens_unavailable"]
    if unavailable:
        state["awaiting"] = "details"
        return finish("no_match", {
            "type": "no_match", "reason": "lens_unavailable",
            "question": ("Your prescription format is valid, but " + unavailable[0]
                         + ". Nothing was ordered — change the prescription or "
                         "pick a different lens option."),
        })
    fmt_ok = not any(k == "prescription_format" for k, _ in rx_issues)
    if not fmt_ok and state.get("rx"):
        pseudo = {"sku_id": "RX_CHECK",
                  "frame_type": (state.get("frame_type")
                                 or state.get("_product_frame_type") or ""),
                  "frame_shape": (state.get("shapes") or [""])[0],
                  "frame_material": state.get("material") or ""}
        v = skills.check_rx_compatibility(
            pseudo, state["rx"], _lens_for(state), trace, label="PRIMARY")
        if v["status"] == "HARD_FAIL" and (
                "power_above_catalog_range" in v["issues"]
                or "rimless_high_power" in v["issues"]):
            card = _escalation_card(
                v, [{"sku_id": None, "wearer_id": "PRIMARY", **v}])
            return finish("optician_escalation", card,
                          extra={"guard": {"verdict": "VETO_RX_ESCALATE",
                                           "issues": v["issues"]},
                                 "rx_verdict": v})
    if not fmt_ok and (slots.get("rx_mode") or slots.get("rx")):
        state["awaiting"] = "details"
        state["pending_missing"] = [k for k, _ in rx_issues]
        has_rx_text = bool(
            re.search(r"\b(?:prescription|rx|sph|cyl|axis|pd)\b", message, re.I)
            and re.search(r"\d", message))
        intro = ("That prescription doesn't match the format I can read."
                 if slots.get("rx") or has_rx_text else None)
        return finish("clarify", _clarify_card(rx_issues, state, intro=intro))
    if state.get("rx") and state.get("rx_mode") == "new_rx" and fmt_ok:
        pseudo = {"sku_id": "RX_CHECK",
                  "frame_type": (state.get("frame_type")
                                 or state.get("_product_frame_type") or ""),
                  "frame_shape": (state.get("shapes") or [""])[0],
                  "frame_material": state.get("material") or ""}
        v = skills.check_rx_compatibility(
            pseudo, state["rx"], _lens_for(state), trace, label="PRIMARY")
        if v["status"] == "HARD_FAIL":
            card = _escalation_card(
                v, [{"sku_id": None, "wearer_id": "PRIMARY", **v}])
            return finish("optician_escalation", card,
                          extra={"guard": {"verdict": "VETO_RX_ESCALATE",
                                           "issues": v["issues"]},
                                 "rx_verdict": v})

    fields_complete = not _missing_fields(state)

    # 5. Selection / basket building
    selected = None
    if slots.get("selected_sku"):
        selected = next((o for o in options
                         if o["sku_id"] == slots["selected_sku"]), None)
        if selected is None:
            row = db.one("select * from catalog where sku_id = %s",
                         [slots["selected_sku"]])
            if row:
                selected = {"sku_id": row["sku_id"], "title": row["title"],
                            "frame_paise": row["price_paise"],
                            "lens_type": _lens_for(state), "total_paise": None}
                if not state.get("pincode"):
                    pre = _missing_fields(state)
                    card = _clarify_card(
                        [("pincode", "your 6-digit delivery PIN code")], state)
                    state["awaiting"] = "details"
                    state["pending_sku"] = row["sku_id"]
                    state["pending_missing"] = [k for k, _ in pre]
                    return finish("clarify", card)
    elif slots.get("selection_ordinal") and options:
        idx = slots["selection_ordinal"] - 1
        if 0 <= idx < len(options):
            selected = options[idx]
    elif (state.get("pending_sku") and prev_awaiting == "details"
          and not slots.get("edit")
          and plan.act == "ORDER"):
        pending = state.get("pending_sku")
        selected = next((o for o in options if o["sku_id"] == pending), None)
        if selected is None:
            row = db.one("select sku_id, title, price_paise, image_url "
                         "from catalog where sku_id = %s", [pending])
            if row:
                selected = {"sku_id": row["sku_id"], "title": row["title"],
                            "frame_paise": row["price_paise"],
                            "lens_type": _lens_for(state), "total_paise": None,
                            "image_url": row.get("image_url")}

    if selected:
        pre = _missing_fields(state)
        if pre:
            state["awaiting"] = "details"
            state["pending_sku"] = selected["sku_id"]
            state["pending_missing"] = [k for k, _ in pre]
            return finish("clarify", _clarify_card(
                pre, state, intro="Before I can prepare the order"))
        state.pop("pending_sku", None)
        pick_list = [(selected, wearer_ctx[0] if len(wearer_ctx) >= 2 else None)]
        qty_target = state.get("qty") or 1
        if qty_target > 1 and not state.get("basket"):
            for o in options:
                if len(pick_list) >= qty_target:
                    break
                if o["sku_id"] != selected["sku_id"]:
                    pick_list.append((o, None))
            state["last_basket_titles"] = [
                {"title": o["title"], "wearer_label": "you",
                 "lens_type": o["lens_type"]} for o, _ in pick_list]
        state["basket"] = state.get("basket") or []
        existing = {b["sku_id"] for b in state["basket"]}
        for opt, wr in pick_list:
            if opt["sku_id"] not in existing:
                state["basket"] += _build_basket(state, [(opt, wr)])
                existing.add(opt["sku_id"])
        if not state.get("last_basket_titles"):
            state["last_basket_titles"] = [
                {"title": b["title"], "wearer_label": b.get("wearer_label", "you"),
                 "lens_type": b["lens_type"]} for b in state["basket"]]
        payment = state.get("payment_status")
        if slots.get("affirmative") or payment:
            res = _commit(state, trace, payment_status=payment or "UNPAID",
                          use_gold=(state.get("gold_choice") == "with"
                                    or bool(state.get("has_active_gold"))),
                          idempotency_key=idempotency_key)
            return finish(res["type"], res["card"],
                          extra={"guard": res.get("guard"),
                                 "pricing": res.get("pricing")})
        card = _confirm_card(state, trace, payment)
        return finish(card["type"], card)

    # 6. Gold advice question
    if slots.get("gold_question") and not slots.get("basket_choice"):
        if not fields_complete:
            state["awaiting"] = "details"
            state["pending_missing"] = [k for k, _ in _missing_fields(state)]
            card = _clarify_card(_missing_fields(state), state)
            return finish("clarify", card)
        options, meta = _search_and_quote(state, trace, limit=3, stock=stock)
        if not options:
            card = _relax_card(state, meta, trace)
            return finish("no_match", card)
        state["last_options"] = options
        picks = [(o, None) for o in options[: max(1, state.get("qty") or 1)]]
        state["basket"] = _build_basket(state, picks)
        state["last_basket_titles"] = [
            {"title": b["title"], "wearer_label": "you",
             "lens_type": b["lens_type"]} for b in state["basket"]]
        advice = _gold_advice(state, trace)
        advice["options"] = options
        state["awaiting"] = "confirm"
        state["awaiting_payment"] = state.get("payment_status") or "UNPAID"
        state["quoted_total_paise"] = advice["no_gold_total_paise"]
        state["quoted_use_gold"] = False
        advice["question"] += (" Want this option? Say 'add it without Gold' "
                               "or 'add with Gold'.")
        advice["asked"] = "gold_choice"
        advice["failing_field"] = "gold_choice"
        advice["missing"] = ["gold_choice"]
        advice["locked"] = _active_constraints(state)
        return finish("gold_advice", advice)

    # 7. Confirm / commit flow
    awaiting = state.get("awaiting") == "confirm" and bool(state.get("basket"))
    if slots.get("affirmative") and awaiting:
        if re.search(r"\bdrop\s+it\b|\bcancel\b", message, re.I):
            state["basket"] = []
            state["awaiting"] = None
            return finish("clarify", {"type": "clarify",
                                      "question": "Dropped the basket — nothing was charged."})
        payment = state.get("payment_status") or state.get("awaiting_payment")
        use_gold = (state.get("gold_choice") == "with"
                    or bool(state.get("has_active_gold")))
        res = _commit(state, trace, payment_status=payment or "UNPAID",
                      use_gold=use_gold, idempotency_key=idempotency_key)
        return finish(res["type"], res["card"],
                      extra={"guard": res.get("guard"),
                             "pricing": res.get("pricing")})
    if slots.get("affirmative") and options and not state.get("basket"):
        qty_target = max(1, state.get("qty") or 1)
        picks = [(o, None) for o in options[:qty_target]]
        state["basket"] = _build_basket(state, picks)
        state["last_basket_titles"] = [
            {"title": b["title"], "wearer_label": "you",
             "lens_type": b["lens_type"]} for b in state["basket"]]
        payment = state.get("payment_status")
        use_gold = (state.get("gold_choice") == "with"
                    or bool(state.get("has_active_gold")))
        res = _commit(state, trace, payment_status=payment or "UNPAID",
                      use_gold=use_gold, idempotency_key=idempotency_key)
        return finish(res["type"], res["card"],
                      extra={"guard": res.get("guard"),
                             "pricing": res.get("pricing")})

    # 8. Basket A/B decision
    if slots.get("basket_choice") and state.get("basket"):
        use_gold = slots["basket_choice"] == "B"
        if use_gold:
            state["gold_choice"] = "with"
        payment = state.get("payment_status") or state.get("awaiting_payment")
        res = _commit(state, trace, payment_status=payment or "UNPAID",
                      use_gold=use_gold, idempotency_key=idempotency_key)
        return finish(res["type"], res["card"],
                      extra={"guard": res.get("guard"),
                             "pricing": res.get("pricing")})

    # 9. Gold add/without mid-confirm
    if slots.get("gold_choice") and state.get("basket") and slots.get("affirmative"):
        use_gold = slots["gold_choice"] == "with"
        if use_gold:
            state["gold_choice"] = "with"
        payment = state.get("payment_status") or state.get("awaiting_payment")
        res = _commit(state, trace, payment_status=payment or "UNPAID",
                      use_gold=use_gold, idempotency_key=idempotency_key)
        return finish(res["type"], res["card"],
                      extra={"guard": res.get("guard"),
                             "pricing": res.get("pricing")})

    # 10. Wearer add ("Add mine for ₹2,100 now") / defer
    if slots.get("add_wearer") and options:
        wearer = next((w for w in wearer_ctx if w["id"] == slots["add_wearer"]),
                      wearer_ctx[0] if wearer_ctx else None)
        cap = slots.get("price_cap_paise") or state.get("budget_paise")
        pick = next((o for o in options
                     if cap is None or (o.get("total_payable") or o.get("total_paise") or 0) <= cap), options[0])
        if not state.get("basket"):
            state["basket"] = _build_basket(state, [(pick, wearer)])
        elif all(b["wearer_id"] != (wearer or {}).get("id", "PRIMARY")
                 for b in state["basket"]):
            state["basket"] += _build_basket(state, [(pick, wearer)])
        state["last_basket_titles"] = [
            {"title": b["title"], "wearer_label": b.get("wearer_label", "you"),
             "lens_type": b["lens_type"]} for b in state["basket"]]
        if slots.get("defer_wearer"):
            state["wearers"] = [w for w in wearer_ctx
                                if w["id"] != slots["defer_wearer"]]
        payment = state.get("payment_status")
        res = _commit(state, trace, payment_status=payment or "UNPAID",
                      use_gold=bool(state.get("has_active_gold")))
        return finish(res["type"], res["card"],
                      extra={"guard": res.get("guard")})
    if slots.get("defer_wearer"):
        state["basket"] = [b for b in state.get("basket", [])
                           if b["wearer_id"] != slots["defer_wearer"]]
        state["wearers"] = [w for w in wearer_ctx
                            if w["id"] != slots["defer_wearer"]]

    # 11. Search flow — abstain early when decision fields are missing
    if browse_req or pure_browse:
        return finish("explore", _explore_card(
            state, trace, stock, message=message,
            reply_summary=plan.reply_summary))
    if slots.get("greeting") and not state.get("basket") and not state.get("last_options"):
        return finish("clarify", {
            "type": "clarify",
            "question": ("Hi! Tell me what you'd like to shop for — frame shape/"
                         "colour/type, budget, lens type, delivery PIN and date. "
                         "You can shop as a guest; no saved profile is needed."),
            "missing": ["greeting"], "locked": {}})
    missing = _missing_fields(state)
    # The missing-info gate only fires while the user is ordering (ORDER);
    if (plan.act == "CHITCHAT" and slots.get("affirmative")
            and not state.get("awaiting") and not state.get("pending_sku")
            and not state.get("last_options") and not state.get("basket")):
        return finish("clarify", {
            "type": "clarify",
            "question": ("There's nothing to confirm yet. Tell me which frame "
                         "you'd like to order or what you'd like to shop for."),
            "missing": [], "locked": {}})
    # any browse/ambiguous turn falls back to an explore card instead.
    if missing and plan.act not in ("ORDER", "CHECK_FACT") \
            and not state.get("basket") and not state.get("pending_missing"):
        return finish("explore", _explore_card(
            state, trace, stock, message=message,
            reply_summary=plan.reply_summary))
    if not missing:
        probe_search = {
            "frame_size": state.get("frame_size"),
            "shapes": state.get("shapes"), "colors": state.get("colors"),
            "gender": state.get("gender"), "material": state.get("material"),
            "frame_type": state.get("frame_type"),
            "lightweight": state.get("lightweight", False),
            "exclude_sunglasses": not state.get("wants_sunglasses", False),
        }
        probe = skills.filter_catalog(probe_search, trace, limit=200, stock=stock)
        style_missing = _style_missing(state, len(probe))
        if style_missing:
            missing = style_missing
    if missing:
        if not slots.get("product_mentioned") and not state.get("last_options") \
                and not slots.get("greeting") and not any(state.get(k) for k in
                            ("budget_paise", "colors", "shapes", "frame_size",
                             "rx_mode", "zero_power", "pending_missing")):
            return finish("clarify", {
                "type": "clarify",
                "question": ("Tell me what you're looking for — budget, frame "
                             "colour/shape, size and lens type? "
                             "You can shop as a guest; no saved profile is needed.")})
        fmt_intro = _format_error_intro(state, slots, message)
        early_intro = None if fmt_intro else _early_unavailable_intro(
            state, slots, trace, stock)
        if early_intro:
            missing = _missing_fields(state) or missing
        state["awaiting"] = "details"
        state["pending_missing"] = [k for k, _ in missing]
        if state.get("selected_sku") and plan.act != "BROWSE":
            state["pending_sku"] = state["selected_sku"]
        if fmt_intro or early_intro:
            card = _clarify_card(missing, state, intro=fmt_intro or early_intro)
        elif any(k in ("face_shape", "complexion") for k, _ in missing):
            intro = (f"{len(probe)} frames match this filter — to narrow to the best "
                     "3 for you, tell me")
            card = _clarify_card(missing, state, intro=intro)
        else:
            card = _clarify_card(missing, state)
        return finish("clarify", card)

    options, meta = _search_and_quote(state, trace, limit=3, stock=stock)
    if not options:
        card = _relax_card(state, meta, trace)
        return finish("no_match", card)
    state["last_options"] = options
    lens_type = meta["lens_type"]
    pin = meta["pin"]
    summary = _summary_text(state)

    # Deadline impossible for every candidate -> honest ETA block, no commit.
    # Keep every other collected slot and the pending question intact so the
    # user only fixes the deadline, never re-enters earlier details.
    if state.get("deadline_iso") and all(o.get("deadline_missed") for o in options):
        earliest = options[0]
        state["awaiting"] = state.get("awaiting") or "confirm"
        state["pending_missing"] = ["deadline_iso"]
        state["last_deadline"] = state.get("deadline_iso")
        card = {
            "type": "eta_block",
            "reason": "deadline",
            "question": (f"No option can reach {state.get('pincode')} by "
                         f"{state.get('deadline_label')}. Earliest verified delivery "
                         f"is {earliest.get('eta_latest_date')} for "
                         f"{earliest['total_label']}. Want a later deadline or "
                         "check pickup? Your other details are saved."),
            "options": options, "deadline_iso": state.get("deadline_iso"),
            "eta_date": earliest.get("eta_latest_date"),
            "earliest_option": earliest,
            "failing_field": "deadline_iso",
            "missing": ["deadline_iso"],
            "locked": _active_constraints(state),
        }
        return finish("eta_block", card)

    # Multi-wearer plan: run Rx check per wearer (zero cross-contamination)
    wearer_plan = []
    if len(wearer_ctx) >= 2:
        frame0 = db.one("select * from catalog where sku_id = %s",
                        [options[0]["sku_id"]])
        for w in wearer_ctx:
            lens_w = _lens_for(state, w)
            rxv = skills.check_rx_compatibility(frame0, _rx_for(state, w),
                                                lens_w, trace, label=w["id"])
            wearer_plan.append({
                "wearer_id": w["id"], "label": w.get("label"),
                "lens_type": lens_w, "lens_label": _lens_label(lens_w, meta["rules"]),
                "rx_status": rxv["status"], "issues": rxv.get("issues", []),
            })

    # Saved-Rx flow stops for explicit confirmation before any commit
    if state.get("rx_mode") == "saved_rx" and len(wearer_ctx) < 2:
        state["basket"] = _build_basket(state, [(options[0], None)])
        state["last_basket_titles"] = [{"title": b["title"], "wearer_label": "you",
                                        "lens_type": b["lens_type"]}
                                       for b in state["basket"]]
        card = _confirm_card(state, trace, state.get("payment_status"))
        card["options"] = options
        return finish(card["type"], card)

    # Multi-pair basket without active Gold: show Basket A vs Basket B
    if (state.get("qty") or 1) >= 2 and not state.get("has_active_gold") \
            and not state.get("basket"):
        qty_target = int(state.get("qty") or 2)
        picks = [(o, None) for o in options[:qty_target]]
        state["basket"] = _build_basket(state, picks)
        state["last_basket_titles"] = [
            {"title": b["title"], "wearer_label": "you",
             "lens_type": b["lens_type"]} for b in state["basket"]]
        advice = _gold_advice(state, trace)
        a, b_total = advice["no_gold_total_paise"], advice["gold_total_paise"]
        advice["type"] = "basket_compare"
        advice["basket_a_total_paise"] = a
        advice["basket_b_total_paise"] = b_total
        advice["basket_a_label"] = fmt_inr(a)
        advice["basket_b_label"] = fmt_inr(b_total)
        advice["gold_savings_paise"] = a - b_total
        advice["items"] = [{"title": x["title"], "lens_type": x["lens_type"],
                            "lens_label": _lens_label(x["lens_type"], meta["rules"]),
                            "sku_id": x["sku_id"]}
                           for x in state["basket"]]
        advice["options"] = options
        advice["question"] = (
            f"Basket A (no Gold): {fmt_inr(a)}. Basket B (with "
            f"{fmt_inr(advice['gold_fee_paise'])} Gold membership + best eligible "
            f"Gold offer): {fmt_inr(b_total)}. "
            + (f"Gold saves you {fmt_inr(a - b_total)} today after its fee. "
               "Reply 'Add Gold and go with Basket B', or 'confirm' for Basket A."
               if b_total < a else
               f"Gold costs {fmt_inr(b_total - a)} more on this basket — continue "
               "without Gold. Reply 'confirm' for Basket A."))
        state["awaiting"] = "confirm"
        state["awaiting_payment"] = state.get("payment_status") or "UNPAID"
        state["quoted_total_paise"] = a
        state["quoted_use_gold"] = False
        return finish("basket_compare", advice)

    card = {
        "type": "options",
        "summary": summary,
        "question": (f"Here are {len(options)} verified options — {summary}, all-in "
                     f"price with {_lens_label(lens_type, meta['rules']).lower()}, "
                     f"stock and ETA checked for PIN {state.get('pincode')}. Reply "
                     "with an option number or 'confirm'."),
        "options": options,
        "lens_type": lens_type,
        "pincode": state.get("pincode"),
        "eta_label": options[0].get("eta_label"),
        "style_note": meta.get("style_note"),
    }
    if meta.get("style_note"):
        card["question"] = meta["style_note"] + ". " + card["question"]
    state["awaiting"] = "options"
    state["pending_missing"] = []
    if state.get("has_active_gold"):
        card["gold_membership"] = {
            "active": True, "fee_paise": 0,
            "discount_applied": True,
            "note": "Gold already active — eligible discount applied, no ₹400 fee charged again.",
        }
    if len(wearer_ctx) >= 2:
        card["wearer_plan"] = wearer_plan
        needs = [w for w in wearer_plan if w["rx_status"] == "NEED_RX"]
        if needs:
            card["question"] = (
                f"Here are {len(options)} options for you. I also logged your "
                f"{needs[0]['label']}'s {needs[0]['lens_label']} pair — I need their "
                "prescription (SPH, CYL/AXIS, PD) before pricing that pair; it never "
                "shares your saved Rx. Reply 'add mine for ₹2,100' to place your pair "
                "now, or send their prescription to add both.")
    if state.get("cod_requested"):
        card["question"] += (
            f" COD verified: eligible up to {fmt_inr(meta['rules']['cod_max_paise'])}."
            if all(o["cod_eligible"] for o in options)
            else " COD isn't available on the pricier options.")
    return finish("options", card)
