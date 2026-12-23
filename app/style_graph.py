"""Deterministic style & functional ontology over the real catalogue columns.

Two halves:
1. Ontology: weighted nodes (occasions, vibes, functional needs), explicit
   avoid rules and pop-culture aliases, resolved into one deterministic vector
   by resolve_ontology(nodes, explicit_avoids).
2. Grounding helpers: vocabulary loaded from Postgres (VALID_SHAPES,
   VALID_COLORS, VALID_MATERIALS, VALID_RIM_TYPES...), deterministic natural
   language extraction (used as a fallback or pre-fill for the LLM turn
   compiler), plan normalisation and the hybrid scorer over catalog rows.

Everything here is pure Python over already-fetched rows; no network or model
calls, so scoring stays reproducible and testable.
"""
from __future__ import annotations

import json
import math
import re
import time
from difflib import SequenceMatcher
from typing import Any

# ---------------------------------------------------------------------------
# Vocabulary (loaded from Postgres and cached; fallback keeps tests hermetic)
# ---------------------------------------------------------------------------
_FALLBACK_VOCAB = {
    "shapes": ["aviator", "cat-eye", "clubmaster", "geometric", "oval",
               "rectangle", "round", "square"],
    "colors": ["Black", "Blue", "Brown", "Crystal", "Gold", "Grey", "Gunmetal",
               "Pink", "Red", "Silver", "Tortoise", "Transparent"],
    "materials": ["Acetate", "Metal", "Polycarbonate", "Stainless Steel",
                  "TR90", "Titanium", "Ultem", "Wire"],
    "rim_types": ["Full Rim", "Half Rim", "Rimless"],
    "pastel_labels": ["sheer pastel", "light pastel", "soft pastel",
                      "cool mid-tone", "warm mid-tone", "deep tone"],
    "finish_types": ["glossy", "matte", "polished_metallic"],
    "frame_sizes": ["Narrow", "Medium", "Wide", "Extra Narrow", "Extra Wide"],
}
_VOCAB_CACHE: dict[str, Any] = {"at": 0.0, "data": None}
_VOCAB_TTL_S = 600.0


def _shape_key(s: str) -> str:
    return re.sub(r"\s+", "-", (s or "").strip().lower())


def load_vocab(force: bool = False) -> dict:
    """Real enum values straight from the catalogue tables, cached in-process."""
    now = time.time()
    if not force and _VOCAB_CACHE["data"] is not None and now - _VOCAB_CACHE["at"] < _VOCAB_TTL_S:
        return _VOCAB_CACHE["data"]
    data = {k: list(v) for k, v in _FALLBACK_VOCAB.items()}
    try:
        import app.db as db
        rows = db.query(
            "select distinct frame_shape from catalog where coalesce(frame_shape,'') <> ''")
        shapes = sorted({_shape_key(r["frame_shape"]) for r in rows})
        if shapes:
            data["shapes"] = shapes
        rows = db.query(
            "select distinct frame_color from catalog where coalesce(frame_color,'') <> ''")
        colors = sorted({r["frame_color"].strip() for r in rows if r["frame_color"].strip()})
        if colors:
            data["colors"] = colors
        rows = db.query(
            "select distinct frame_material from catalog where coalesce(frame_material,'') <> ''")
        mats = sorted({r["frame_material"].strip() for r in rows if r["frame_material"].strip()})
        if mats:
            data["materials"] = mats
        rows = db.query(
            "select distinct frame_type from catalog where coalesce(frame_type,'') <> ''")
        rims = sorted({r["frame_type"].strip() for r in rows if r["frame_type"].strip()})
        if rims:
            data["rim_types"] = rims
        rows = db.query(
            "select distinct frame_size from catalog where coalesce(frame_size,'') <> ''")
        sizes = sorted({r["frame_size"].strip() for r in rows if r["frame_size"].strip()})
        if sizes:
            data["frame_sizes"] = sizes
        rows = db.query(
            "select distinct pastel_label from frame_search_factors "
            "where coalesce(pastel_label,'') <> ''")
        labels = sorted({r["pastel_label"] for r in rows})
        if labels:
            data["pastel_labels"] = labels
        rows = db.query(
            "select distinct finish_type from frame_search_factors "
            "where coalesce(finish_type,'') <> ''")
        finish = sorted({r["finish_type"] for r in rows})
        if finish:
            data["finish_types"] = finish
    except Exception:
        pass
    data["shape_labels"] = {s: " ".join(p.title() for p in s.split("-")) for s in data["shapes"]}
    data["color_families"] = sorted({color_family(c) for c in data["colors"]} - {""})
    _VOCAB_CACHE["at"] = now
    _VOCAB_CACHE["data"] = data
    return data


_INFLECTION_SUFFIXES = ("ish", "like", "shaped", "eyed", "ed", "es", "er", "est",
                        "ly", "al", "ic", "y", "s")


def _fuzzy_tokens(text: str) -> list[str]:
    low = re.sub(r"[_\-/]+", " ", str(text or "").lower())
    return [t for t in re.findall(r"[a-z0-9]+", low) if t]


def _fuzzy_stem(word: str) -> str:
    w = word
    for suf in _INFLECTION_SUFFIXES:
        if len(w) - len(suf) >= 3 and w.endswith(suf):
            w = w[:-len(suf)]
            break
    if len(w) >= 4 and w[-1] == w[-2]:
        w = w[:-1]
    return w


def _token_similarity(a: str, b: str) -> float:
    if a == b:
        return 1.0
    sa, sb = _fuzzy_stem(a), _fuzzy_stem(b)
    if sa == sb:
        return 1.0
    if len(sa) >= 4 and len(sb) >= 4 and (sa.startswith(sb) or sb.startswith(sa)):
        return 0.94
    return SequenceMatcher(None, sa, sb).ratio()


def fuzzy_match(value: Any, candidates: list[str],
                threshold: float = 0.8) -> str | None:
    """Map an arbitrary user/LLM word to the closest real catalogue value.

    No per-synonym table: it compares stemmed tokens (so rounded -> round,
    squarish -> square, cat eyed -> cat eye, metallic -> metal, greyish -> grey)
    and picks the best fuzzy candidate above the threshold.
    """
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    val_norm = " ".join(_fuzzy_tokens(raw))
    best, best_score = None, 0.0
    val_tokens = _fuzzy_tokens(raw)
    val_grams = val_tokens + [" ".join(val_tokens[i:i + 2])
                              for i in range(len(val_tokens) - 1)]
    for cand in candidates:
        c_norm = " ".join(_fuzzy_tokens(cand))
        if not c_norm:
            continue
        if val_norm == c_norm:
            return cand
        c_tokens = _fuzzy_tokens(cand)
        score = 0.0
        if len(c_tokens) > 1:
            gram = " ".join(c_tokens)
            score = max(_token_similarity(g, gram) for g in val_grams
                        if " " in g) if any(" " in g for g in val_grams) else 0.0
            score = max(score, SequenceMatcher(None, val_norm, c_norm).ratio())
        else:
            score = max((_token_similarity(t, c_tokens[0]) for t in val_tokens),
                        default=0.0)
            score = max(score, SequenceMatcher(None, val_norm, c_norm).ratio())
        if score > best_score:
            best, best_score = cand, score
    return best if best_score >= threshold else None


_FUZZY_STOP = {
    "show", "me", "some", "any", "frame", "frames", "glasses", "spectacles",
    "eyeglasses", "specs", "pair", "pairs", "look", "looks", "like", "want",
    "need", "find", "browse", "search", "please", "with", "without", "and",
    "the", "for", "that", "this", "are", "is", "of", "in", "on", "to", "a",
    "an", "my", "your", "very", "more", "less", "kind", "type", "style",
    "sort", "something", "give", "extra", "get", "buy", "order",
}


def fuzzy_extract_terms(text: str, candidates: list[str],
                        threshold: float = 0.82) -> list[str]:
    """Find catalogue values in free text via stem/similarity matching."""
    words = re.findall(r"[a-z]+", (text or "").lower())
    out: list[str] = []
    seen: set[str] = set()
    for n in (2, 1):
        for i in range(len(words) - n + 1):
            gram_words = words[i:i + n]
            if all(w in _FUZZY_STOP or len(w) < 3 for w in gram_words):
                continue
            if n == 1 and gram_words[0] in _FUZZY_STOP:
                continue
            hit = fuzzy_match(" ".join(gram_words), candidates, threshold=threshold)
            if hit and hit not in seen:
                seen.add(hit)
                out.append(hit)
    return out


def canonical_shape(value: Any, vocab: dict | None = None) -> str | None:
    if value is None:
        return None
    v = _shape_key(str(value))
    aliases = {"cat eye": "cat-eye", "cat-eye": "cat-eye", "rectangular": "rectangle",
               "wayfarer": "rectangle", "browline": "clubmaster", "round": "round",
               "squared": "square"}
    v = aliases.get(v, v)
    vv = vocab or load_vocab()
    if v in vv["shapes"]:
        return v
    hit = fuzzy_match(v, vv["shapes"], threshold=0.8)
    if hit:
        return hit
    if v.replace("-", " ") == "cat eye":
        return "cat-eye" if "cat-eye" in vv["shapes"] else None
    return None


def canonical_color(value: Any, vocab: dict | None = None) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    vv = vocab or load_vocab()
    low = raw.lower()
    for c in vv["colors"]:
        if c.lower() == low:
            return c
    fam_defaults = {"black": "Black", "blue": "Blue", "brown": "Brown",
                    "pink": "Pink", "red": "Red", "gold": "Gold",
                    "silver": "Silver", "grey": "Grey", "gray": "Grey",
                    "gunmetal": "Gunmetal", "tortoise": "Tortoise",
                    "transparent": "Transparent", "clear": "Transparent",
                    "green": "Green", "purple": "Purple", "orange": "Orange",
                    "yellow": "Yellow", "white": "White"}
    if low in fam_defaults:
        return fam_defaults[low]
    hit = fuzzy_match(raw, vv["colors"], threshold=0.82)
    if hit:
        return hit
    fam = fuzzy_match(low, list(fam_defaults), threshold=0.82)
    if fam:
        return fam_defaults[fam]
    return None


def canonical_material(value: Any, vocab: dict | None = None) -> str | None:
    if value is None:
        return None
    vv = vocab or load_vocab()
    low = str(value).strip().lower()
    for m in vv["materials"]:
        if m.lower() == low:
            return m
    hit = fuzzy_match(low, vv["materials"], threshold=0.8)
    if hit:
        return hit
    aliases = {"metallic": "Metal", "plastic": "TR90", "acetate ": "Acetate"}
    return aliases.get(low)


def canonical_rim(value: Any, vocab: dict | None = None) -> str | None:
    if value is None:
        return None
    vv = vocab or load_vocab()
    low = str(value).strip().lower().replace("_", " ")
    low = {"rimless": "rimless", "full rim": "full rim", "full-rim": "full rim",
           "half rim": "half rim", "half-rim": "half rim", "semi rimless": "half rim"}.get(low, low)
    for r in vv["rim_types"]:
        if r.lower() == low:
            return r
    hit = fuzzy_match(low, vv["rim_types"], threshold=0.8)
    if hit:
        return hit
    if re.search(r"\b(rimless|no\s+rim|frameless)\b", low):
        for r in vv["rim_types"]:
            if r.lower() == "rimless":
                return r
    if re.search(r"\bhalf[\s-]*rim", low):
        for r in vv["rim_types"]:
            if r.lower() == "half rim":
                return r
    return None


# ---------------------------------------------------------------------------
# Colour family + derived continuous attributes from real columns
# ---------------------------------------------------------------------------
COLOR_FAMILY_ORDER = (
    "transparent", "pink", "purple", "red", "orange", "yellow", "gold",
    "brown", "tortoise", "green", "blue", "silver", "grey", "black", "white",
)

METAL_MATERIALS = {"metal", "stainless steel", "titanium", "wire"}
LIGHT_MATERIALS = {"tr90", "ultem", "polycarbonate", "non-metal"}


def color_family(name: Any) -> str:
    v = str(name or "").lower()
    if not v:
        return ""
    if "gold" in v and "rose" in v:
        return "gold"
    if "tortoise" in v or "demi" in v or "amber" in v:
        return "tortoise"
    if "pink" in v or "rose" in v:
        return "pink"
    # tinted transparent colours keep their tint family (Brown Transparent -> brown)
    for fam in COLOR_FAMILY_ORDER:
        if fam != "transparent" and fam in v:
            return fam
    if "transparent" in v or "crystal" in v or "clear" in v or "milky" in v or "ice" in v:
        return "transparent"
    return "multi"


def color_family_of_row(row: dict) -> str:
    fam = color_family(row.get("frame_color"))
    if fam == "transparent" and row.get("transparent_frame"):
        pass
    return fam


PASTEL_VALUE = {
    "sheer pastel": 0.86, "light pastel": 0.78, "soft pastel": 0.64,
    "cool mid-tone": 0.46, "warm mid-tone": 0.42, "deep tone": 0.16,
}


def row_pastelness(row: dict) -> float:
    v = row.get("pastelness")
    if isinstance(v, (int, float)):
        return max(0.0, min(1.0, float(v)))
    label = (row.get("pastel_label") or "").lower()
    if label in PASTEL_VALUE:
        return PASTEL_VALUE[label]
    hi = row.get("hedge_intervals") or {}
    if isinstance(hi, str):
        try:
            hi = json.loads(hi)
        except Exception:
            hi = {}
    iv = ((hi.get("pastelness") or {}).get("interval")) if isinstance(hi, dict) else None
    if isinstance(iv, (list, tuple)) and len(iv) == 2:
        return max(0.0, min(1.0, (float(iv[0]) + float(iv[1])) / 2.0))
    return 0.35


def row_alpha(row: dict) -> float:
    """Estimated visual opacity in 0..1: 1 = opaque, ~0.5 = see-through."""
    name = str(row.get("frame_color") or "").lower()
    if row.get("transparent_frame"):
        return 0.5
    if any(w in name for w in ("transparent", "crystal", "sheer", "clear", "milky")):
        return 0.55
    if "demi" in name:
        return 0.85
    return 0.98


def row_weight_grams(row: dict) -> float:
    for key in ("weight_grams", "weight_proxy"):
        v = row.get(key)
        if isinstance(v, (int, float)):
            return float(v)
    hi = row.get("hedge_intervals") or {}
    if isinstance(hi, str):
        try:
            hi = json.loads(hi)
        except Exception:
            hi = {}
    iv = ((hi.get("weight_grams") or {}).get("interval")) if isinstance(hi, dict) else None
    if isinstance(iv, (list, tuple)) and len(iv) == 2:
        return (float(iv[0]) + float(iv[1])) / 2.0
    return 20.0


SHAPE_SUPERELLIPSE = {
    "round": 2.0, "oval": 2.2, "cat-eye": 2.4, "aviator": 2.6,
    "clubmaster": 2.9, "geometric": 3.0, "square": 3.5, "rectangle": 4.2,
}
SHAPE_ASPECT = {
    "round": 1.08, "oval": 1.25, "cat-eye": 1.33, "aviator": 1.16,
    "clubmaster": 1.22, "geometric": 1.17, "square": 1.2, "rectangle": 1.45,
}


def row_shape(row: dict) -> str:
    s = row.get("shape_category") or row.get("frame_shape")
    key = _shape_key(str(s or ""))
    return {"cat eye": "cat-eye"}.get(key, key)


def row_superellipse(row: dict) -> float:
    shape = row_shape(row)
    prior = SHAPE_SUPERELLIPSE.get(shape, 2.8)
    measured = row.get("superellipse_n")
    if not isinstance(measured, (int, float)):
        return prior
    # most measured values collapse to 2.0 (the fit floor); blend with the
    # shape prior so continuous nudges still separate rounds from rectangles
    if abs(float(measured) - 2.0) < 0.05:
        return 0.35 * float(measured) + 0.65 * prior
    return 0.7 * float(measured) + 0.3 * prior


def row_aspect(row: dict) -> float:
    v = row.get("aspect_ratio")
    if isinstance(v, (int, float)) and v > 0:
        return float(v)
    return SHAPE_ASPECT.get(row_shape(row), 1.25)


def row_frame_width(row: dict) -> float | None:
    for key in ("frame_width_mm", "catalog_frame_width_mm"):
        v = row.get(key)
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
    hi = row.get("hedge_intervals") or {}
    if isinstance(hi, str):
        try:
            hi = json.loads(hi)
        except Exception:
            hi = {}
    iv = ((hi.get("frame_width_mm") or {}).get("interval")) if isinstance(hi, dict) else None
    if isinstance(iv, (list, tuple)) and len(iv) == 2:
        return (float(iv[0]) + float(iv[1])) / 2.0
    return None


def row_bridge(row: dict) -> float | None:
    v = row.get("bridge_mm")
    if isinstance(v, (int, float)) and v > 0:
        return float(v)
    return None


# ---------------------------------------------------------------------------
# Ontology nodes: weighted preferences over real columns
# keys: shapes, colors, materials, rim_types, finish (weights 0..1)
#       superellipse_n / rim_thickness / alpha / pastel / aspect / width /
#       bridge / weight (target intervals on continuous axes)
#       price_bias (0..1, higher = prefer cheaper), style_terms (lexical),
#       internal_avoids, lens_addon, summary
# ---------------------------------------------------------------------------
OCCASION_NODES: dict[str, dict] = {
    "wedding_festive": {
        "shapes": {"cat-eye": 0.55, "oval": 0.45, "round": 0.35, "geometric": 0.35,
                   "rectangle": 0.25, "aviator": 0.2, "square": 0.2},
        "colors": {"gold": 0.9, "pink": 0.55, "red": 0.45, "brown": 0.4,
                   "silver": 0.35, "transparent": 0.25, "tortoise": 0.3},
        "materials": {"metal": 0.55, "titanium": 0.5, "acetate": 0.4,
                      "stainless steel": 0.4},
        "rim_types": {"full rim": 0.5, "half rim": 0.35, "rimless": 0.2},
        "finish": {"polished_metallic": 0.7, "glossy": 0.4, "matte": 0.15},
        "pastel": (0.25, 0.95),
        "rim_thickness": (0.8, 3.4),
        "aspect": (1.05, 1.5),
        "style_terms": ["festive", "wedding", "party", "gold", "embellished", "classic"],
        "summary": "Wedding & festive: polished warm metals, golds and graceful shapes",
    },
    "office_boardroom": {
        "shapes": {"rectangle": 0.85, "square": 0.55, "geometric": 0.45, "oval": 0.3},
        "colors": {"black": 0.85, "grey": 0.65, "gold": 0.3, "silver": 0.45,
                   "brown": 0.4, "tortoise": 0.3, "blue": 0.2},
        "materials": {"metal": 0.55, "titanium": 0.55, "acetate": 0.4,
                      "stainless steel": 0.45},
        "rim_types": {"full rim": 0.55, "half rim": 0.4, "rimless": 0.25},
        "finish": {"matte": 0.45, "polished_metallic": 0.45, "glossy": 0.25},
        "shape_superellipse": (2.6, 4.6),
        "rim_thickness": (0.8, 3.2),
        "style_terms": ["office", "formal", "boardroom", "work", "professional", "minimal"],
        "internal_avoids": ["not_chunky", "not_flashy", "not_kiddish"],
        "summary": "Office & boardroom: clean structured shapes in black, gunmetal or metal",
    },
    "daily_casual": {
        "shapes": {"rectangle": 0.55, "round": 0.5, "square": 0.45, "oval": 0.35,
                   "clubmaster": 0.45, "aviator": 0.35, "cat-eye": 0.25},
        "colors": {"black": 0.5, "transparent": 0.5, "tortoise": 0.55, "brown": 0.45,
                   "blue": 0.35, "grey": 0.35},
        "materials": {"acetate": 0.5, "tr90": 0.4, "metal": 0.35},
        "rim_types": {"full rim": 0.5, "half rim": 0.4, "rimless": 0.3},
        "rim_thickness": (0.8, 3.6),
        "price_bias": 0.45,
        "style_terms": ["casual", "everyday", "daily", "versatile", "easy"],
        "summary": "Daily casual: easy neutral frames for every day",
    },
    "date_night": {
        "shapes": {"cat-eye": 0.6, "oval": 0.45, "round": 0.4, "geometric": 0.4},
        "colors": {"gold": 0.55, "black": 0.45, "brown": 0.4, "tortoise": 0.4,
                   "pink": 0.45, "red": 0.35, "transparent": 0.3},
        "materials": {"metal": 0.45, "acetate": 0.45, "titanium": 0.4},
        "finish": {"glossy": 0.45, "polished_metallic": 0.45, "matte": 0.2},
        "rim_thickness": (0.6, 3.0),
        "aspect": (1.1, 1.5),
        "style_terms": ["date", "evening", "dinner", "night out", "glam"],
        "summary": "Date night: sleek shapes with a refined gloss or metallic finish",
    },
    "college_study": {
        "shapes": {"round": 0.55, "rectangle": 0.5, "square": 0.4, "oval": 0.35},
        "colors": {"black": 0.5, "transparent": 0.55, "blue": 0.35, "brown": 0.4,
                   "grey": 0.3, "tortoise": 0.35},
        "materials": {"tr90": 0.45, "acetate": 0.45, "metal": 0.35},
        "rim_thickness": (0.6, 3.2),
        "price_bias": 0.75,
        "lens_addon": "blue_cut",
        "style_terms": ["college", "student", "study", "campus", "school", "reading"],
        "summary": "College & study: light budget-friendly frames, blue-cut friendly",
    },
    "travel_outdoor": {
        "shapes": {"aviator": 0.75, "rectangle": 0.45, "round": 0.35, "square": 0.35},
        "colors": {"brown": 0.55, "grey": 0.45, "black": 0.4, "blue": 0.35,
                   "green": 0.3},
        "materials": {"titanium": 0.55, "metal": 0.45, "tr90": 0.35},
        "rim_types": {"full rim": 0.45, "half rim": 0.4, "rimless": 0.3},
        "rim_thickness": (0.4, 2.6),
        "style_terms": ["travel", "outdoor", "trip", "vacation", "holiday", "beach"],
        "summary": "Travel & outdoors: slim, sturdy frames in earthy neutral tones",
    },
    "gym_active": {
        "shapes": {"rectangle": 0.45, "round": 0.4, "oval": 0.45, "aviator": 0.35},
        "colors": {"black": 0.5, "blue": 0.4, "grey": 0.35, "transparent": 0.3},
        "materials": {"tr90": 0.95, "ultem": 0.85, "polycarbonate": 0.85,
                      "non-metal": 0.6, "acetate": 0.15},
        "rim_thickness": (0.6, 3.2),
        "style_terms": ["gym", "workout", "sports", "sport", "active", "running",
                        "cycling", "cricket", "training"],
        "summary": "Gym & active: flexible TR90 / Ultem builds that stay put",
    },
}

VIBE_NODES: dict[str, dict] = {
    "minimal_quiet_luxury": {
        "shapes": {"round": 0.45, "oval": 0.45, "rectangle": 0.4, "geometric": 0.3},
        "colors": {"gold": 0.55, "silver": 0.55, "grey": 0.45, "black": 0.4,
                   "transparent": 0.35, "brown": 0.3, "tortoise": 0.3},
        "materials": {"titanium": 0.55, "metal": 0.45, "acetate": 0.35},
        "rim_thickness": (0.3, 2.3),
        "alpha": (0.4, 1.0),
        "finish": {"matte": 0.45, "polished_metallic": 0.4, "glossy": 0.2},
        "pastel": (0.25, 0.95),
        "style_terms": ["minimal", "minimalist", "understated", "subtle", "quiet",
                        "luxury", "sleek", "simple"],
        "internal_avoids": ["not_chunky", "not_flashy"],
        "summary": "Quiet luxury: slim profiles in understated metals and neutrals",
    },
    "bold_statement": {
        "shapes": {"geometric": 0.65, "cat-eye": 0.6, "square": 0.5, "aviator": 0.4},
        "colors": {"red": 0.55, "black": 0.5, "pink": 0.45, "blue": 0.4,
                   "gold": 0.4, "orange": 0.45, "purple": 0.45},
        "rim_types": {"full rim": 0.65, "half rim": 0.25, "rimless": 0.05},
        "rim_thickness": (2.0, 6.0),
        "finish": {"glossy": 0.5, "polished_metallic": 0.4},
        "style_terms": ["bold", "statement", "loud", "dramatic", "eye-catching",
                        "striking", "stand out"],
        "summary": "Bold statement: thicker rims and confident colours",
    },
    "intellectual_startup_founder": {
        "shapes": {"rectangle": 0.55, "round": 0.5, "geometric": 0.4, "square": 0.3},
        "colors": {"black": 0.75, "tortoise": 0.55, "grey": 0.4,
                   "transparent": 0.4, "brown": 0.3},
        "materials": {"acetate": 0.55, "titanium": 0.45, "metal": 0.3},
        "rim_thickness": (0.8, 3.1),
        "finish": {"matte": 0.45, "glossy": 0.35, "polished_metallic": 0.25},
        "style_terms": ["founder", "startup", "intellectual", "nerdy", "geek",
                        "professor", "consultant", "smart"],
        "summary": "Founder energy: thin acetate or titanium rectangles and rounds in quiet neutrals",
    },
    "retro_vintage": {
        "shapes": {"clubmaster": 0.9, "round": 0.6, "oval": 0.45, "aviator": 0.45,
                   "square": 0.3},
        "colors": {"tortoise": 0.9, "brown": 0.65, "gold": 0.45, "black": 0.3},
        "materials": {"acetate": 0.55, "metal": 0.4},
        "rim_types": {"full rim": 0.5, "half rim": 0.45, "rimless": 0.1},
        "rim_thickness": (1.2, 4.0),
        "style_terms": ["retro", "vintage", "classic", "old school", "heritage",
                        "70s", "80s", "tortoise", "browline"],
        "summary": "Retro vintage: tortoise and browline clubmasters with warm tones",
    },
    "soft_approachable": {
        "shapes": {"round": 0.7, "oval": 0.65, "cat-eye": 0.35, "aviator": 0.25},
        "colors": {"pink": 0.65, "tortoise": 0.45, "brown": 0.4,
                   "transparent": 0.55, "blue": 0.35, "gold": 0.3},
        "rim_thickness": (0.6, 2.9),
        "alpha": (0.35, 1.0),
        "pastel": (0.45, 1.0),
        "finish": {"glossy": 0.4, "matte": 0.3, "polished_metallic": 0.25},
        "style_terms": ["soft", "approachable", "friendly", "gentle", "cute",
                        "pretty", "pastel", "sweet"],
        "summary": "Soft and approachable: rounded shapes in pastel and translucent tones",
    },
    "sharp_executive": {
        "shapes": {"rectangle": 0.9, "square": 0.65, "cat-eye": 0.35},
        "colors": {"black": 0.85, "grey": 0.65, "gold": 0.35, "silver": 0.45,
                   "brown": 0.3},
        "materials": {"metal": 0.6, "titanium": 0.6, "acetate": 0.5},
        "rim_types": {"full rim": 0.55, "half rim": 0.35, "rimless": 0.2},
        "rim_thickness": (1.0, 3.4),
        "shape_superellipse": (2.8, 4.7),
        "style_terms": ["sharp", "executive", "boss", "ceo", "power", "authority",
                        "confident"],
        "internal_avoids": ["not_kiddish"],
        "summary": "Sharp executive: structured rectangles in black, gunmetal and metal",
    },
    "harry_potter_round_wire": {
        "shapes": {"round": 1.0, "oval": 0.45, "geometric": 0.15},
        "colors": {"black": 0.6, "silver": 0.45, "gold": 0.35, "brown": 0.35,
                   "grey": 0.35},
        "materials": {"wire": 0.95, "metal": 0.75, "titanium": 0.65,
                      "stainless steel": 0.45, "acetate": 0.1},
        "rim_types": {"full rim": 0.6, "half rim": 0.15, "rimless": 0.2},
        "rim_thickness": (0.1, 1.7),
        "shape_superellipse": (1.5, 2.15),
        "aspect": (1.0, 1.25),
        "finish": {"polished_metallic": 0.5, "matte": 0.25, "glossy": 0.15},
        "style_terms": ["round", "wire", "thin", "harry potter", "wizard", "round wire"],
        "summary": "Harry Potter look: thin round wire frames",
    },
    "trendy_editorial": {
        "shapes": {"geometric": 0.65, "oval": 0.5, "cat-eye": 0.5, "square": 0.4,
                   "round": 0.3},
        "colors": {"transparent": 0.65, "silver": 0.4, "gold": 0.4, "pink": 0.35,
                   "blue": 0.3},
        "rim_thickness": (0.4, 2.6),
        "alpha": (0.3, 0.9),
        "finish": {"glossy": 0.55, "polished_metallic": 0.35},
        "style_terms": ["trendy", "editorial", "fashion", "fashionable",
                        "instagram", "aesthetic", "sculptural", "geometric"],
        "summary": "Trendy editorial: sculptural geometric and translucent frames",
    },
}

FUNCTIONAL_NODES: dict[str, dict] = {
    "less_eye_strain": {
        "colors": {"transparent": 0.3, "brown": 0.3, "black": 0.25, "tortoise": 0.3},
        "finish": {"matte": 0.55, "glossy": 0.2, "polished_metallic": 0.15},
        "materials": {"tr90": 0.45, "ultem": 0.4, "titanium": 0.4, "acetate": 0.3},
        "rim_thickness": (0.4, 2.8),
        "weight": (10.0, 21.0),
        "lens_addon": "blue_cut",
        "style_terms": ["eye strain", "tired eyes", "eye fatigue", "comfortable"],
        "summary": "Less eye strain: lightweight fit and blue-cut lens suggestion",
    },
    "no_dark_circles_concealing": {
        "shapes": {"rectangle": 0.5, "square": 0.45, "oval": 0.45, "clubmaster": 0.5,
                   "round": 0.25, "cat-eye": 0.35},
        "colors": {"tortoise": 0.45, "black": 0.45, "brown": 0.45, "transparent": 0.25},
        "rim_types": {"full rim": 0.7, "half rim": 0.45, "rimless": 0.0},
        "rim_thickness": (1.2, 3.4),
        "aspect": (0.95, 1.6),
        "style_terms": ["dark circles", "under-eye", "conceal", "browline"],
        "internal_avoids": ["not_rimless"],
        "summary": "Hide dark circles: taller lenses and a visible top rim to frame the eye area",
    },
    "all_day_screen_comfort": {
        "finish": {"matte": 0.55, "glossy": 0.2, "polished_metallic": 0.15},
        "rim_thickness": (0.4, 2.6),
        "weight": (10.0, 21.0),
        "materials": {"tr90": 0.45, "ultem": 0.4, "titanium": 0.45, "acetate": 0.3},
        "lens_addon": "blue_cut",
        "style_terms": ["screen", "laptop", "computer", "monitor", "all day", "wfh"],
        "summary": "All-day screen comfort: light matte frames with a blue-cut lens suggestion",
    },
    "high_power_friendly": {
        "shapes": {"rectangle": 0.55, "square": 0.5, "round": 0.45, "oval": 0.35},
        "rim_types": {"full rim": 0.85, "half rim": 0.2, "rimless": 0.0},
        "rim_thickness": (1.2, 4.2),
        "frame_width": (108.0, 139.0),
        "style_terms": ["high power", "high prescription", "thick lenses", "high minus"],
        "internal_avoids": ["not_rimless", "not_oversized"],
        "summary": "High power friendly: full-rim frames with compact widths to keep lens edges thin",
    },
    "driving_glare_reduction": {
        "shapes": {"rectangle": 0.5, "square": 0.45, "aviator": 0.45, "round": 0.25},
        "colors": {"brown": 0.55, "grey": 0.5, "black": 0.35},
        "finish": {"matte": 0.4, "glossy": 0.3, "polished_metallic": 0.25},
        "lens_addon": "anti_glare",
        "style_terms": ["driving", "drive", "glare", "headlights", "night drive"],
        "summary": "Driving glare: anti-glare lens suggestion with neutral frames",
    },
    "low_bridge_no_slip": {
        "shapes": {"round": 0.45, "rectangle": 0.45, "aviator": 0.35, "oval": 0.35},
        "materials": {"tr90": 0.55, "ultem": 0.5, "acetate": 0.45,
                      "polycarbonate": 0.35},
        "bridge": (15.0, 23.0),
        "rim_thickness": (0.6, 3.2),
        "style_terms": ["low bridge", "no slip", "non-slip", "slides down", "flat nose"],
        "summary": "Low bridge, no slip: wider bridge fit in snug acetate or TR90",
    },
    "backup_budget_pair": {
        "materials": {"tr90": 0.45, "polycarbonate": 0.45, "acetate": 0.35},
        "rim_thickness": (0.6, 3.2),
        "price_bias": 1.0,
        "style_terms": ["backup", "second pair", "spare", "budget", "affordable", "cheap"],
        "summary": "Backup pair: affordable, easy-wear frames",
    },
}

# Pop-culture aliases resolve to concrete trait targets over the same axes
ALIASES: dict[str, dict] = {
    "harry potter": {
        "nodes": ["harry_potter_round_wire"],
        "shapes": {"round": 1.0, "oval": 0.35},
        "materials": {"wire": 0.95, "metal": 0.8, "titanium": 0.6},
        "rim_thickness": (0.1, 1.7),
        "shape_superellipse": (1.5, 2.15),
        "colors": {"black": 0.6, "silver": 0.45, "gold": 0.35},
        "summary": "Harry Potter look: thin round wire frames",
    },
    "clark kent": {
        "shapes": {"rectangle": 1.0, "square": 0.4},
        "colors": {"black": 1.0},
        "rim_types": {"full rim": 0.85, "half rim": 0.1},
        "rim_thickness": (1.6, 4.2),
        "shape_superellipse": (3.2, 4.9),
        "aspect": (1.25, 1.6),
        "summary": "Clark Kent look: bold black rectangular frames",
    },
    "steve jobs": {
        "shapes": {"round": 0.85, "oval": 0.55},
        "colors": {"silver": 0.6, "grey": 0.5, "transparent": 0.4, "black": 0.3},
        "materials": {"wire": 0.7, "titanium": 0.8, "metal": 0.5},
        "rim_types": {"rimless": 1.0, "half rim": 0.1},
        "rim_thickness": (0.05, 1.3),
        "shape_superellipse": (1.6, 2.4),
        "finish": {"polished_metallic": 0.45, "matte": 0.35},
        "summary": "Steve Jobs look: rimless ultra-minimal round frames in titanium tones",
    },
    "vintage librarian": {
        "nodes": ["retro_vintage"],
        "shapes": {"clubmaster": 0.95, "round": 0.5, "oval": 0.3},
        "colors": {"tortoise": 1.0, "brown": 0.7},
        "rim_types": {"half rim": 0.55, "full rim": 0.4},
        "rim_thickness": (1.4, 4.0),
        "shape_superellipse": (2.2, 3.6),
        "summary": "Vintage librarian: tortoise browline / clubmaster frames",
    },
    "wizard": {"nodes": ["harry potter"]},
    "superman": {"nodes": ["clark kent"]},
    "librarian": {"nodes": ["vintage librarian"]},
    "barbie girl": {
        "shapes": {"oval": 0.7, "cat eye": 0.65, "round": 0.35},
        "colors": {"pink": 1.0, "transparent": 0.45, "red": 0.25},
        "materials": {"acetate": 0.55, "tr90": 0.35},
        "finish": {"glossy": 0.65, "matte": 0.15},
        "summary": "Barbie-inspired look: glossy playful pink frames in oval or cat-eye shapes",
    },
    "john wick": {
        "shapes": {"square": 0.7, "rectangle": 0.85, "oval": 0.3},
        "colors": {"black": 1.0},
        "rim_types": {"full rim": 0.9},
        "rim_thickness": (1.4, 3.4),
        "shape_superellipse": (3.4, 5.2),
        "aspect": (1.15, 1.45),
        "summary": "John Wick look: sharp all-black rectangular frames",
    },
    "k-pop idol": {
        "shapes": {"cat eye": 0.5, "round": 0.5, "oval": 0.45, "geometric": 0.3},
        "colors": {"transparent": 0.65, "silver": 0.45, "gold": 0.4, "black": 0.35},
        "materials": {"titanium": 0.5, "metal": 0.45, "acetate": 0.4},
        "rim_thickness": (0.6, 3.0),
        "summary": "K-pop idol look: slim trendy metal or clear acetate frames",
    },
    "matrix": {
        "shapes": {"oval": 0.6, "round": 0.5, "rectangle": 0.35},
        "colors": {"black": 1.0},
        "materials": {"metal": 0.6, "acetate": 0.4},
        "rim_thickness": (0.5, 2.2),
        "summary": "Matrix look: sleek slim all-black frames",
    },
}

# Explicit avoid rules: hard exclusions + continuous penalties
AVOID_RULES: dict[str, dict] = {
    "not_chunky": {
        "max_rim_thickness": 4.0, "hard_max_rim_thickness": 5.2,
        "missing_geometry_penalty": 0.15, "penalty": 0.45,
        "reason": "not chunky",
    },
    "not_bright_pink": {
        "forbid_bright_pink": True, "bright_pink_pastel_below": 0.38,
        "bright_pink_chroma_min": 26.0, "penalty": 0.85,
        "reason": "not bright pink",
    },
    "not_completely_clear": {
        "forbid_clear": True, "clear_pastel_below": 0.42,
        "clear_chroma_below": 8.0, "penalty": 0.85,
        "reason": "not completely clear",
    },
    "not_metal": {
        "exclude_materials": ["metal", "stainless steel", "titanium", "wire"],
        "reason": "not metal",
    },
    "not_heavy": {
        "max_rim_thickness": 3.6, "hard_max_rim_thickness": 4.6,
        "max_weight_grams": 23.5, "penalty": 0.55,
        "reason": "not heavy",
    },
    "not_rimless": {
        "exclude_rim_types": ["rimless"],
        "reason": "not rimless",
    },
    "not_oversized": {
        "exclude_sizes": ["wide", "extra wide"],
        "max_frame_width_mm": 146.0, "penalty": 0.8,
        "reason": "not oversized",
    },
    "not_kiddish": {
        "playful_colors": ["pink", "orange", "yellow", "purple", "red"],
        "playful_pastel_below": 0.34, "penalty": 0.5,
        "reason": "not kiddish",
    },
    "not_flashy": {
        "flashy_colors": ["gold", "red", "pink", "orange", "yellow", "purple"],
        "flashy_min_chroma": 34.0, "flashy_chroma_weight": 0.45,
        "reason": "not flashy",
    },
}


LENS_LABELS = {
    "blue_cut": "Blue-cut lenses (reduces screen glare)",
    "anti_glare": "Anti-glare lenses (cuts headlight glare)",
}


def _norm_key(key: str) -> str:
    return re.sub(r"[\s_\-]+", " ", str(key or "").strip().lower())


_OCCASION_BY_NORM = {_norm_key(k): k for k in OCCASION_NODES}
_VIBE_BY_NORM = {_norm_key(k): k for k in VIBE_NODES}
_FUNCTIONAL_BY_NORM = {_norm_key(k): k for k in FUNCTIONAL_NODES}
_ALIAS_BY_NORM = {_norm_key(k): k for k in ALIASES}


def _parts_for_node(key: str, _seen: set | None = None) -> list[dict]:
    seen = _seen if _seen is not None else set()
    nk = _norm_key(key)
    if not nk or nk in seen:
        return []
    seen.add(nk)
    if nk in _OCCASION_BY_NORM:
        return [OCCASION_NODES[_OCCASION_BY_NORM[nk]]]
    if nk in _VIBE_BY_NORM:
        return [VIBE_NODES[_VIBE_BY_NORM[nk]]]
    if nk in _FUNCTIONAL_BY_NORM:
        return [FUNCTIONAL_NODES[_FUNCTIONAL_BY_NORM[nk]]]
    if nk in _ALIAS_BY_NORM:
        alias = ALIASES[_ALIAS_BY_NORM[nk]]
        parts: list[dict] = []
        for ref in alias.get("nodes") or []:
            parts.extend(_parts_for_node(ref, seen))
        own = dict(alias)
        own.pop("nodes", None)
        if own:
            parts.append(own)
        return parts
    return []


def _merge_parts(parts: list[dict]) -> dict:
    def _weights(field: str) -> dict:
        acc: dict[str, float] = {}
        for p in parts:
            for k, w in (p.get(field) or {}).items():
                kk = k if field == "shapes" else k.lower()
                acc[kk] = acc.get(kk, 0.0) + float(w)
        if not acc:
            return {}
        top = max(acc.values()) or 1.0
        return {k: round(v / top, 3) for k, v in sorted(acc.items(), key=lambda kv: -kv[1])}

    def _interval(*fields: str):
        mids, halves = [], []
        for p in parts:
            iv = None
            for f in fields:
                if p.get(f) is not None:
                    iv = tuple(p[f])
                    break
            if iv is None:
                continue
            lo, hi = float(iv[0]), float(iv[1])
            mids.append((lo + hi) / 2.0)
            halves.append((hi - lo) / 2.0)
        if not mids:
            return None
        mid = sum(mids) / len(mids)
        half = sum(halves) / len(halves)
        return {"min": round(max(0.0, mid - half), 3), "max": round(mid + half, 3)}

    lens_addons: dict[str, float] = {}
    for p in parts:
        if p.get("lens_addon"):
            lens_addons[p["lens_addon"]] = lens_addons.get(p["lens_addon"], 0.0) + 1.0
    suggested_lens = (max(lens_addons, key=lens_addons.get) if lens_addons else None)
    price_bias = max([float(p.get("price_bias") or 0.0) for p in parts] or [0.0])
    tags: list[str] = []
    for p in parts:
        for t in p.get("style_terms") or []:
            if t not in tags:
                tags.append(t)
    summaries: list[str] = []
    for p in parts:
        s = p.get("summary")
        if s and s not in summaries:
            summaries.append(s)
    internal_avoids: list[str] = []
    for p in parts:
        for a in p.get("internal_avoids") or []:
            if a not in internal_avoids:
                internal_avoids.append(a)
    return {
        "shape_scores": _weights("shapes"),
        "color_families": _weights("colors"),
        "materials": _weights("materials"),
        "rim_types": _weights("rim_types"),
        "finish": _weights("finish"),
        "target_superellipse_n": _interval("superellipse_n", "shape_superellipse"),
        "target_rim_thickness": _interval("rim_thickness", "rim_thickness_mm"),
        "target_alpha": _interval("alpha", "frame_alpha"),
        "target_pastelness": _interval("pastel", "pastelness"),
        "target_aspect_ratio": _interval("aspect", "aspect_ratio"),
        "target_frame_width_mm": _interval("frame_width", "frame_width_mm"),
        "target_bridge_mm": _interval("bridge", "bridge_mm"),
        "target_weight_grams": _interval("weight", "weight_grams"),
        "price_bias": round(price_bias, 3),
        "boost_tags": tags,
        "summaries": summaries,
        "internal_avoids": internal_avoids,
        "lens_addons": sorted(lens_addons),
        "suggested_lens_addon": suggested_lens,
    }


def _empty_vector() -> dict:
    return {
        "shape_scores": {}, "color_families": {}, "materials": {},
        "rim_types": {}, "finish": {},
        "target_superellipse_n": None, "target_rim_thickness": None,
        "target_alpha": None, "target_pastelness": None,
        "target_aspect_ratio": None, "target_frame_width_mm": None,
        "target_bridge_mm": None, "target_weight_grams": None,
        "price_bias": 0.0, "boost_tags": [], "avoid_rules": [],
        "suggested_lens_addon": None, "lens_suggestions": [],
        "reason_summary": "", "summaries": [],
    }


def resolve_ontology(nodes: Any, explicit_avoids: list[str] | None = None) -> dict:
    """Resolve ontology node ids (and aliases) + avoids into one deterministic
    scoring vector. `nodes` may be a list of ids or a dict with
    occasion_nodes / vibe_nodes / functional_nodes lists."""
    if isinstance(nodes, dict):
        ids: list[str] = []
        for k in ("occasion_nodes", "vibe_nodes", "functional_nodes"):
            ids.extend([str(x) for x in (nodes.get(k) or [])])
    elif isinstance(nodes, str):
        ids = [nodes]
    else:
        ids = [str(x) for x in (nodes or [])]

    parts: list[dict] = []
    seen: set[str] = set()
    for node_id in ids:
        nk = _norm_key(node_id)
        if nk in seen:
            continue
        got = _parts_for_node(node_id, seen)
        parts.extend(got)

    merged = _merge_parts(parts) if parts else _merge_parts([])
    rules: list[dict] = []

    def _add_rule(rid: str, internal: bool = False):
        base = AVOID_RULES.get(rid)
        if not base:
            return
        if any(r.get("rule") == rid for r in rules):
            return
        rule = {"rule": rid, "internal": internal}
        rule.update(json.loads(json.dumps(base)))
        rules.append(rule)

    for a in merged.get("internal_avoids") or []:
        _add_rule(a, internal=True)
    for a in explicit_avoids or []:
        _add_rule(str(a), internal=False)

    summaries = list(merged.get("summaries") or [])
    if summaries:
        reason = " · ".join(summaries[:2])
        if len(summaries) > 2:
            reason += f" + {len(summaries) - 2} more"
    else:
        reason = "Catalog-grounded semantic match"
    if explicit_avoids:
        readable = ", ".join(a.replace("not_", "no ").replace("_", " ") for a in explicit_avoids)
        reason += f". Avoiding: {readable}"

    suggested = merged.get("suggested_lens_addon")
    lens_suggestions = []
    for lt in merged.get("lens_addons") or []:
        lens_suggestions.append({
            "lens_type": lt,
            "label": LENS_LABELS.get(lt, lt),
            "optional": True,
            "auto_charge": False,
            "reason": "Suggested for eye comfort — add it at checkout only if you want it",
        })
    suggested_lens = suggested or (lens_suggestions[0]["lens_type"] if lens_suggestions else None)

    return {
        "shape_scores": merged["shape_scores"],
        "color_families": merged["color_families"],
        "materials": merged["materials"],
        "rim_types": merged["rim_types"],
        "finish": merged["finish"],
        "target_superellipse_n": merged["target_superellipse_n"],
        "target_rim_thickness": merged["target_rim_thickness"],
        "target_alpha": merged["target_alpha"],
        "target_pastelness": merged["target_pastelness"],
        "target_aspect_ratio": merged["target_aspect_ratio"],
        "target_frame_width_mm": merged["target_frame_width_mm"],
        "target_bridge_mm": merged["target_bridge_mm"],
        "target_weight_grams": merged["target_weight_grams"],
        "price_bias": merged["price_bias"],
        "boost_tags": merged["boost_tags"],
        "avoid_rules": rules,
        "suggested_lens_addon": suggested_lens,
        "lens_suggestions": lens_suggestions,
        "reason_summary": reason,
        "summaries": summaries,
    }


# ---------------------------------------------------------------------------
# Deterministic natural-language extraction (fallback / pre-fill for LLM)
# ---------------------------------------------------------------------------
_ALIAS_PATTERNS = [
    ("harry potter", re.compile(r"\bharry[\s-]*potter\b|\bwizard(?:ry)?\b", re.I)),
    ("clark kent", re.compile(r"\bclark[\s-]*kent\b|\bsuperman\b", re.I)),
    ("steve jobs", re.compile(r"\bsteve[\s-]*jobs\b", re.I)),
    ("vintage librarian", re.compile(r"\bvintage\s+librarian\b|\blibrarian\b", re.I)),
    ("barbie girl", re.compile(r"\bbarbie(?:\s+girl)?\b", re.I)),
    ("john wick", re.compile(r"\bjohn[\s-]*wick\b", re.I)),
    ("k-pop idol", re.compile(r"\bk[\s-]*pop(?:\s+idol)?\b|\bkpop(?:\s+idol)?\b", re.I)),
    ("matrix", re.compile(r"\b(the\s+)?matrix\b|\bneo\b", re.I)),
]
_ALIAS_TO_NODE = {
    "harry potter": "harry potter",
    "wizard": "harry potter",
    "clark kent": "clark kent",
    "superman": "clark kent",
    "steve jobs": "steve jobs",
    "vintage librarian": "vintage librarian",
    "librarian": "vintage librarian",
    "barbie girl": "barbie girl",
    "john wick": "john wick",
    "k-pop idol": "k-pop idol",
    "matrix": "matrix",
}

_OCCASION_PATTERNS = {
    "wedding_festive": re.compile(
        r"\b(wedding|shaadi|shadi|marriage|bride|groom|bridal|festive|festival|"
        r"diwali|mehendi|sangeet|reception|engagement|celebrat\w*)\b", re.I),
    "office_boardroom": re.compile(
        r"\b(office|boardroom|board room|workplace|work|meeting|formal|corporate|"
        r"interview|client|presentation)\b", re.I),
    "daily_casual": re.compile(
        r"\b(casual|everyday|every day|daily|day[-\s]to[-\s]day|errands?)\b", re.I),
    "date_night": re.compile(
        r"\b(date night|date|dinner|evening out|night out|romantic|clubbing|party)\b", re.I),
    "college_study": re.compile(
        r"\b(college|university|student|campus|study|studying|school|reading)\b", re.I),
    "travel_outdoor": re.compile(
        r"\b(travel|travelling|traveling|trip|vacation|holiday|outdoor|trek|"
        r"hiking|beach|flight)\b", re.I),
    "gym_active": re.compile(
        r"\b(gym|workout|sports?|active|running|jogging|cycling|cricket|training|"
        r"exercise|athletic)\b", re.I),
}

_VIBE_PATTERNS = {
    "minimal_quiet_luxury": re.compile(
        r"\b(minimal(?:ist)?|quiet luxury|understated|subtle|sleek|simple|"
        r"clean look|luxur\w*)\b", re.I),
    "bold_statement": re.compile(
        r"\b(bold|statement|dramatic|eye[-\s]?catching|striking|stand out|"
        r"loud|chunky look)\b", re.I),
    "intellectual_startup_founder": re.compile(
        r"\b(founder|startup|start-up|intellectual|nerdy|geeky|geek|professor|"
        r"consultant|smart look|academic)\b", re.I),
    "retro_vintage": re.compile(
        r"\b(retro|vintage|old[-\s]school|classic look|heritage|70s|80s|"
        r"browline)\b", re.I),
    "soft_approachable": re.compile(
        r"\b(soft|approachable|friendly|gentle|cute|pretty|sweet|pastel)\b", re.I),
    "sharp_executive": re.compile(
        r"\b(sharp|executive|boss|ceo|power look|authority|confident|"
        r"business look)\b", re.I),
    "trendy_editorial": re.compile(
        r"\b(trendy|editorial|fashion(?:able)?|instagram(?:mable)?|aesthetic|"
        r"sculptural|avant[-\s]?garde|high fashion)\b", re.I),
}

_FUNCTIONAL_PATTERNS = {
    "less_eye_strain": re.compile(
        r"\b(eye strain|eye fatigue|tired eyes|eyes? (?:hurt|pain|strain)|"
        r"less strain|strain on (?:my |the )?eyes|strained eyes|eye comfort)\b", re.I),
    "no_dark_circles_concealing": re.compile(
        r"\b(dark circles?|under[-\s]?eye bags?|eye bags|hide bags|"
        r"conceal\w*|tired[-\s]?looking)\b", re.I),
    "all_day_screen_comfort": re.compile(
        r"\b(screen|screens|laptop|computer|monitor|all[-\s]day|wfh|work from home|"
        r"coding|zoom)\b", re.I),
    "high_power_friendly": re.compile(
        r"\b(high[-\s]?power(?:ed)?|high prescription|thick lenses|"
        r"high minus|high myopia|strong number|high number)\b", re.I),
    "driving_glare_reduction": re.compile(
        r"\b(driving|drive|glare|headlights?|night drive|on the road)\b", re.I),
    "low_bridge_no_slip": re.compile(
        r"\b(low bridge|flat nose|small nose|no slip|non[-\s]?slip|slips? down|"
        r"slides? down|doesn'?t slip|keeps slipping|bridges?)\b", re.I),
    "backup_budget_pair": re.compile(
        r"\b(backup|back-up|second pair|spare pair|extra pair|budget pair|"
        r"cheap|affordable)\b", re.I),
}

_AVOID_PATTERNS = {
    "not_chunky": re.compile(
        r"\b(?:not|no|avoid|without|don'?t\s+(?:want|like))\s+(?:too\s+)?"
        r"(?:chunky|bulky|thick\s+(?:rims?|frames?)|heavy\s+rims?)\b", re.I),
    "not_bright_pink": re.compile(
        r"\b(?:not|no|avoid|without)\s+(?:too\s+)?(?:bright|hot|loud|neon|vivid)\s+pink\b", re.I),
    "not_completely_clear": re.compile(
        r"\b(?:not|no|avoid|without)\s+(?:completely|fully|totally|too)\s+"
        r"(?:clear|transparent|see[-\s]?through|sheer)\b"
        r"|\b(?:not|no)\s+clear\s+(?:frames?|lenses?|plastic)\b", re.I),
    "not_metal": re.compile(
        r"\b(?:not|no|avoid|without|non)\s*[-\s]?(?:metal(?:lic)?|steel|titanium)\b", re.I),
    "not_heavy": re.compile(
        r"\b(?:not|no|avoid|without)\s+(?:too\s+)?(?:heavy|hefty|weighty)\b", re.I),
    "not_rimless": re.compile(
        r"\b(?:not|no|avoid|without)\s+rimless\b", re.I),
    "not_oversized": re.compile(
        r"\b(?:not|no|avoid|without)\s+(?:too\s+)?(?:oversized|over[-\s]?sized|"
        r"large|big|huge|giant)\b", re.I),
    "not_kiddish": re.compile(
        r"\b(?:not|no|avoid|without)\s+(?:too\s+)?(?:kiddish|kiddie|childish|"
        r"kid[-\s]?like|juvenile|playful)\b", re.I),
    "not_flashy": re.compile(
        r"\b(?:not|no|avoid|without)\s+(?:too\s+)?(?:flashy|blingy|bling|gaudy|"
        r"loud|showy)\b", re.I),
}

_SHAPE_PATTERNS = [
    ("cat-eye", re.compile(r"\bcat[-\s]?eye\b", re.I)),
    ("clubmaster", re.compile(r"\b(clubmaster|browline)\b", re.I)),
    ("aviator", re.compile(r"\baviator\b", re.I)),
    ("geometric", re.compile(r"\bgeometric\b", re.I)),
    ("oval", re.compile(r"\boval\b", re.I)),
    ("rectangle", re.compile(r"\b(rectangle|rectangular|wayfarer)\b", re.I)),
    ("square", re.compile(r"\bsquares?\b", re.I)),
    ("round", re.compile(r"\b(round|circular)\b", re.I)),
]
_FACE_PHRASE_RE = re.compile(r"\b(?:round|oval|square|heart|diamond|oblong)\s+face\b", re.I)

_BETWEEN_SHAPES_RE = re.compile(
    r"\bbetween\s+(round|square|rectangular|rectangle|oval|geometric|cat[-\s]?eye|"
    r"aviator|clubmaster)\s*(?:shape)?\s+and\s+(round|square|rectangular|rectangle|"
    r"oval|geometric|cat[-\s]?eye|aviator|clubmaster)", re.I)
_SHAPE_N = {"round": 2.0, "oval": 2.2, "cat-eye": 2.4, "aviator": 2.6,
            "clubmaster": 2.9, "geometric": 3.0, "square": 3.4,
            "rectangle": 4.2, "rectangular": 4.2}

_COLOR_PATTERNS = [
    ("black", re.compile(r"\bblack\b", re.I)),
    ("blue", re.compile(r"\b(blue|navy|midnight blue)\b", re.I)),
    ("brown", re.compile(r"\b(brown|amber|caramel)\b", re.I)),
    ("tortoise", re.compile(r"\b(tortoise(?:shell)?|demi)\b", re.I)),
    ("transparent", re.compile(r"\b(transparent|crystal|clear|see[-\s]?through|translucent)\b", re.I)),
    ("pink", re.compile(r"\bpink\b", re.I)),
    ("red", re.compile(r"\b(red|maroon|burgundy)\b", re.I)),
    ("gold", re.compile(r"\b(gold|golden|rose gold)\b", re.I)),
    ("silver", re.compile(r"\bsilver\b", re.I)),
    ("grey", re.compile(r"\b(grey|gray|gunmetal|graphite)\b", re.I)),
    ("green", re.compile(r"\b(green|olive|emerald)\b", re.I)),
    ("purple", re.compile(r"\b(purple|violet|lilac|lavender)\b", re.I)),
    ("orange", re.compile(r"\borange\b", re.I)),
    ("yellow", re.compile(r"\byellow\b", re.I)),
    ("white", re.compile(r"\bwhite\b", re.I)),
]
_HEDGED_PINK_RE = re.compile(
    r"\b(barely|hint of|touch of|soft|light|pastel|pale|sheer|subtle|faint|washed)\s+"
    r"(?:pink|rose)\b|\bpink\s+(?:tint|hue|wash)\b", re.I)

_MATERIAL_PATTERNS = [
    ("metal", re.compile(r"\b(metal(?:lic)?|steel|stainless steel)\b", re.I)),
    ("acetate", re.compile(r"\bacetate\b", re.I)),
    ("titanium", re.compile(r"\btitanium\b", re.I)),
    ("tr90", re.compile(r"\btr[-\s]?90\b", re.I)),
    ("ultem", re.compile(r"\bultem\b", re.I)),
    ("polycarbonate", re.compile(r"\bpolycarbonate\b", re.I)),
    ("wire", re.compile(r"\bwire\b", re.I)),
]
_RIM_PATTERNS = [
    ("rimless", re.compile(r"\brimless\b", re.I)),
    ("half rim", re.compile(r"\b(half[-\s]?rim|semi[-\s]?rimless|browline)\b", re.I)),
    ("full rim", re.compile(r"\bfull[-\s]?rim\b", re.I)),
]


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for a, b in spans:
        for i in range(max(0, a), min(len(chars), b)):
            chars[i] = " "
    return "".join(chars)


def _match_spans(regex, text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in regex.finditer(text)]


_NEG_PREFIX_RE = re.compile(
    r"(?:^|\b)(?:not|no|without|except|anything\s+but|other\s+than|"
    r"rather\s+than|instead\s+of|avoid|skip|remove|drop|delete|clear|forget|"
    r"non[-\s]?)\s*(?:a\s+|an\s+|the\s+|any\s+|more\s+)*$", re.I)


def _negated_pos(text: str, start: int) -> bool:
    return bool(_NEG_PREFIX_RE.search(text[max(0, start - 32):start]))


def extract_intent(message: str) -> dict:
    """Deterministic extraction of ontology nodes, avoids, hard enums and
    continuous targets. Returns TurnPlan-compatible fields (all optional)."""
    raw = message or ""
    text = raw.lower()
    occ: list[str] = []
    vibes: list[str] = []
    funcs: list[str] = []
    avoids: list[str] = []
    continuous: dict[str, Any] = {}
    relative_deltas: list[str] = []
    masked_spans: list[tuple[int, int]] = []
    alias_summaries: list[str] = []

    for phrase, rx in _ALIAS_PATTERNS:
        for m in rx.finditer(raw):
            node = _ALIAS_TO_NODE.get(phrase, phrase)
            if node in (OCCASION_NODES | VIBE_NODES | FUNCTIONAL_NODES):
                if node not in vibes:
                    vibes.append(node)
            elif node not in vibes:
                vibes.append(node)
            alias_summaries.append(ALIASES.get(phrase, {}).get("summary", ""))
            masked_spans.append((m.start(), m.end()))

    for node_id, rx in _OCCASION_PATTERNS.items():
        if rx.search(raw):
            occ.append(node_id)
    for node_id, rx in _VIBE_PATTERNS.items():
        if rx.search(raw) and node_id not in vibes:
            vibes.append(node_id)
    for node_id, rx in _FUNCTIONAL_PATTERNS.items():
        if rx.search(raw):
            funcs.append(node_id)

    for aid, rx in _AVOID_PATTERNS.items():
        for m in rx.finditer(raw):
            if aid not in avoids:
                avoids.append(aid)
            masked_spans.append((m.start(), m.end()))

    # ---- continuous shape span: "between round and square" ----
    work = _mask(raw, masked_spans)
    # Face-shape talk ("oval face", "my face is round", "face shape: oval") is
    # a user trait, not a request for frames of that shape.
    work = re.sub(
        r"\b(?:oval|round|square|heart|oblong|diamond|triangle|rectangular?)"
        r"[-\s]*(?:shaped\s+)?face\b"
        r"|\bface\s+shape\b(?:\s*(?:is|:|-)?\s*(?:oval|round|square|heart|oblong|diamond|triangle))?"
        r"|\bmy\s+face\s+(?:is|looks)\s+(?:an?\s+)?(?:oval|round|square|heart|oblong|diamond|triangle|long)\b",
        " ", work, flags=re.I)
    work = re.sub(
        r"\b(?:ray[\s-]?ban|oakley|fastrack|lenskart|vincent\s+chase|"
        r"john\s+jacobs|gucci|prada|armani|versace|dior|chanel|police|"
        r"tommy\s+hilfiger|calvin\s+klein|maui\s+jim|carrera|persol)\b",
        " ", work, flags=re.I)
    work = re.sub(
        r"blue[\s-]*(?:light|cut|block|filter|control|anti[\s-]?glare|reflect)[a-z]*",
        " ", work, flags=re.I)
    work = re.sub(r"\bpin(?:\s*code)?\b\s*(?:to|:|is)?\s*\d{0,6}\b", " ", work,
                  flags=re.I)
    for m in _BETWEEN_SHAPES_RE.finditer(work):
        a = _SHAPE_N.get(m.group(1).lower().replace("cat eye", "cat-eye"), 2.5)
        b = _SHAPE_N.get(m.group(2).lower().replace("cat eye", "cat-eye"), 3.2)
        lo, hi = min(a, b), max(a, b)
        continuous["superellipse_n"] = {
            "min": round(max(1.6, lo + 0.5), 2),
            "max": round(hi + 0.2, 2),
        }
        alias_summaries.append("Between round and square: soft superellipse shapes")
    work = work.replace("\u0000", " ")
    for m in list(_BETWEEN_SHAPES_RE.finditer(work)):
        work = work[:m.start()] + " " * (m.end() - m.start()) + work[m.end():]

    # ---- relative deltas (kept for REFINE_DELTA / DNA) ----
    for word, delta in (("thinner", "thinner_rim"), ("rounder", "rounder"),
                        ("squarer", "squarer"), ("smaller", "smaller"),
                        ("wider", "wider"), ("darker", "darker"),
                        ("lighter", "lighter"), ("more transparent", "more_transparent")):
        if re.search(rf"\b{re.escape(word)}\b", work):
            if delta not in relative_deltas:
                relative_deltas.append(delta)

    # ---- thinner / thicker rim continuous target ----
    if re.search(r"\b(thin(?:ner)?|slim(?:mer)?|fine)\s+(?:metal\s+)?(?:rims?|frames?|wire)\b"
                 r"|\b(?:rims?|frames?)\s+(?:should be|are|be)\s+thin(?:ner)?\b", work):
        continuous["rim_thickness_mm"] = {"min": 0.1, "max": 1.9}
        alias_summaries.append("Thin rims")
    elif re.search(r"\b(thick(?:er)?|chunky)\s+(?:rims?|frames?)\b", work) and not any(
            a == "not_chunky" for a in avoids):
        continuous["rim_thickness_mm"] = {"min": 2.8, "max": 6.0}
        alias_summaries.append("Thicker rims")

    # ---- pink / pastel / transparency continuous targets ----
    color_family_target = None
    hedged_pink = _HEDGED_PINK_RE.search(work)
    if hedged_pink:
        color_family_target = "pink"
        continuous["color_family"] = "pink"
        strong_hedge = re.search(r"\b(barely|hint of|touch of|faint|subtle|washed)\b",
                                 hedged_pink.group(0), re.I)
        continuous["pastel_min"] = 0.58 if strong_hedge else 0.5
        continuous["pastel_intensity"] = {"min": continuous["pastel_min"]}
        alias_summaries.append("Soft, barely-there pink")
    elif re.search(r"\bpastel\b|\bsoft[-\s]tone\w*\b|\bmuted\b|\blight[-\s]colou?r\w*\b", work):
        continuous["pastel_min"] = 0.5
        continuous["pastel_intensity"] = {"min": 0.5}
        alias_summaries.append("Soft pastel tones")
    transparent_ask = bool(re.search(
        r"\b(transparent|translucent|see[-\s]?through|crystal|clear)\b", work)) and not any(
            a in avoids for a in ("not_completely_clear",))
    if transparent_ask:
        if color_family_target:
            continuous["alpha_range"] = [0.35, 0.78]
        else:
            continuous["alpha_range"] = [0.35, 0.85]
        continuous["frame_alpha"] = {
            "min": continuous["alpha_range"][0],
            "max": continuous["alpha_range"][1],
        }
        if not color_family_target:
            alias_summaries.append("Transparent / see-through finish")
    elif any(a == "not_completely_clear" for a in avoids) and not color_family_target:
        continuous["alpha_range"] = [0.35, 0.88]

    # ---- size continuous targets ----
    if re.search(r"\b(slightly\s+smaller|smaller\s+(?:frames?|size)|petite|small\s+face|narrower)\b", work):
        continuous["frame_width_mm"] = {"min": 105, "max": 135}
        alias_summaries.append("Smaller frame width")
    elif re.search(r"\b(slightly\s+wider|wider\s+(?:frames?|fit|size)|broad\s+face)\b", work):
        continuous["frame_width_mm"] = {"min": 138, "max": 156}
        alias_summaries.append("Wider frame fit")
    if re.search(r"\b(taller|lens\s+height|cover\s+(?:the\s+)?under[-\s]?eye)\b", work):
        continuous["aspect_ratio"] = {"min": 1.08, "max": 1.6}
    if re.search(r"\b(lightweight|light\s+weight|light)\b", work) and "not heavy" not in text:
        continuous["weight_grams"] = {"min": 10, "max": 21}

    # ---- hard enums from the masked text (negations tracked separately) ----
    shapes: list[str] = []
    neg_shapes: list[str] = []
    for shape, rx in _SHAPE_PATTERNS:
        for m in rx.finditer(work):
            target = neg_shapes if _negated_pos(work, m.start()) else shapes
            if shape not in target:
                target.append(shape)
    for hit in fuzzy_extract_terms(work, load_vocab()["shapes"], threshold=0.84):
        display = hit.replace("-", " ")
        if display not in shapes and display not in neg_shapes:
            shapes.append(display)
    if "not_oversized" in avoids and "wide" not in work:
        pass

    colors: list[str] = []
    neg_colors: list[str] = []
    if color_family_target == "pink":
        pass  # continuous target handles it; do not hard-string match
    else:
        for color, rx in _COLOR_PATTERNS:
            for m in rx.finditer(work):
                target = neg_colors if _negated_pos(work, m.start()) else colors
                if color not in target:
                    target.append(color)
        for hit in fuzzy_extract_terms(work, load_vocab()["colors"], threshold=0.84):
            key = hit.lower()
            if key not in colors and key not in neg_colors:
                colors.append(key)
        if transparent_ask and "transparent" not in colors:
            colors.append("transparent")
    if any(a == "not_bright_pink" for a in avoids) and "pink" in colors:
        colors.remove("pink")
    negated_values: dict[str, list[str]] = {}
    if neg_shapes:
        negated_values["frame_shape"] = neg_shapes
    if neg_colors:
        negated_values["frame_color"] = neg_colors

    materials: list[str] = []
    for mat, rx in _MATERIAL_PATTERNS:
        if rx.search(work):
            materials.append(mat)
    if "not_metal" in avoids:
        materials = [m for m in materials if m not in ("metal", "titanium", "wire")]

    rims: list[str] = []
    for rim, rx in _RIM_PATTERNS:
        if rx.search(work):
            rims.append(rim)
    if "not_rimless" in avoids:
        rims = [r for r in rims if r != "rimless"]

    if relative_deltas:
        continuous["relative_deltas"] = relative_deltas

    out: dict[str, Any] = {}
    if occ:
        out["occasion_nodes"] = occ
    if vibes:
        out["vibe_nodes"] = vibes
    if funcs:
        out["functional_nodes"] = funcs
    if avoids:
        out["explicit_avoids"] = avoids
    if shapes:
        out["frame_shape"] = shapes
    if colors:
        out["frame_color"] = colors
    if materials:
        out["frame_material"] = materials
    if rims:
        out["rim_type"] = rims
    if continuous:
        out["continuous_targets"] = continuous
    if negated_values:
        out["negated_values"] = negated_values

    summary_parts: list[str] = []
    for s in alias_summaries:
        if s and s not in summary_parts:
            summary_parts.append(s)
    has_semantic = bool(occ or vibes or funcs or avoids or continuous)
    if has_semantic:
        vec = resolve_ontology(
            {"occasion_nodes": occ, "vibe_nodes": vibes,
             "functional_nodes": funcs}, avoids)
        if vec.get("reason_summary") and "Catalog-grounded semantic match" not in vec["reason_summary"]:
            out["reply_summary"] = vec["reason_summary"]
        elif summary_parts:
            out["reply_summary"] = " · ".join(summary_parts)
        else:
            out["reply_summary"] = "Catalog-grounded semantic match"
        out["_resolved"] = vec
    return out


# ---------------------------------------------------------------------------
# Plan normalisation (validates LLM output against real catalogue vocab)
# ---------------------------------------------------------------------------
_ACTS = {"BROWSE", "REFINE_DELTA", "CHECK_FACT", "ORDER", "CONFIRM", "CANCEL",
         "CLARIFY", "CHITCHAT", "CART"}
_CART_OPS = {"add", "view", "remove", "clear", "checkout", "multi_buy",
             "apply_rx", "set_lens"}
_SCOPES = {"REPLACE_SEARCH", "NARROW_SEARCH", "CLEAR_FILTER", "NONE"}
_FACT_TARGETS = {"delivery_eta", "stock", "price_quote", "rx_compat", "offers"}
_KEEP_KEYS = {"frame_shape", "frame_color", "frame_material", "frame_size",
              "frame_type", "style_deltas", "gender", "ontology",
              "continuous_targets", "explicit_avoids"}
_PIN_RE = re.compile(r"^\d{6}$")
_SKU_RE = re.compile(r"^SYN-[A-Za-z0-9]+$")


def _as_list(v: Any) -> list:
    if v is None or v == "":
        return []
    if isinstance(v, (list, tuple, set)):
        return [x for x in v if x not in (None, "")]
    return [v]


def _norm_range(v: Any) -> dict | None:
    if isinstance(v, dict):
        try:
            lo = float(v.get("min", v.get("lo", v.get("gte", 0))))
            hi = float(v.get("max", v.get("hi", v.get("lte", 0))))
        except (TypeError, ValueError):
            return None
        if hi < lo:
            lo, hi = hi, lo
        return {"min": round(lo, 3), "max": round(hi, 3)}
    if isinstance(v, (list, tuple)) and len(v) == 2:
        try:
            lo, hi = float(v[0]), float(v[1])
        except (TypeError, ValueError):
            return None
        if hi < lo:
            lo, hi = hi, lo
        return {"min": round(lo, 3), "max": round(hi, 3)}
    if isinstance(v, (int, float)):
        return {"min": round(float(v), 3), "max": round(float(v), 3)}
    return None


def _sanitise_continuous(raw: Any) -> dict:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key in ("superellipse_n", "rim_thickness_mm", "frame_alpha",
                "pastel_intensity", "aspect_ratio", "frame_width_mm",
                "weight_grams", "bridge_mm"):
        rng = _norm_range(raw.get(key))
        if rng is not None:
            out[key] = rng
    if raw.get("alpha_range") is not None:
        rng = _norm_range(raw.get("alpha_range"))
        if rng is not None:
            out["alpha_range"] = [max(0.0, min(1.0, rng["min"])),
                                  max(0.0, min(1.0, rng["max"]))]
    if raw.get("pastel_min") is not None:
        try:
            out["pastel_min"] = round(max(0.0, min(1.0, float(raw["pastel_min"]))), 3)
        except (TypeError, ValueError):
            pass
    fam = raw.get("color_family")
    if isinstance(fam, str) and fam.lower() in COLOR_FAMILY_ORDER:
        out["color_family"] = fam.lower()
    rel = raw.get("relative_deltas")
    if rel:
        out["relative_deltas"] = [str(x) for x in _as_list(rel)][:8]
    return out


def normalise_turn(raw: Any, vocab: dict | None = None) -> dict | None:
    """Validate / coerce a raw LLM turn object into canonical plan fields.
    Returns None when the payload is unusable."""
    if not isinstance(raw, dict):
        return None
    vv = vocab or load_vocab()
    out: dict[str, Any] = {}

    act = str(raw.get("act") or "").strip().upper()
    if act in _ACTS:
        out["act"] = act
    scope = str(raw.get("scope_op") or "").strip().upper()
    if scope in _SCOPES:
        out["scope_op"] = scope
    ft = raw.get("fact_target")
    if isinstance(ft, str) and ft.strip().lower() in _FACT_TARGETS:
        out["fact_target"] = ft.strip().lower()

    occ = []
    for n in _as_list(raw.get("occasion_nodes")):
        nk = _norm_key(n)
        if nk in _OCCASION_BY_NORM:
            occ.append(_OCCASION_BY_NORM[nk])
    out["occasion_nodes"] = list(dict.fromkeys(occ))

    vib = []
    for n in _as_list(raw.get("vibe_nodes")):
        nk = _norm_key(n)
        if nk in _VIBE_BY_NORM:
            vib.append(_VIBE_BY_NORM[nk])
        elif nk in _ALIAS_BY_NORM:
            vib.append(_ALIAS_BY_NORM[nk])
    out["vibe_nodes"] = list(dict.fromkeys(vib))

    fun = []
    for n in _as_list(raw.get("functional_nodes")):
        nk = _norm_key(n)
        if nk in _FUNCTIONAL_BY_NORM:
            fun.append(_FUNCTIONAL_BY_NORM[nk])
    out["functional_nodes"] = list(dict.fromkeys(fun))

    av = []
    for a in _as_list(raw.get("explicit_avoids")):
        key = _norm_key(a).replace(" ", "_")
        if key in AVOID_RULES:
            av.append(key)
        elif key.startswith("no_") and ("not_" + key[3:]) in AVOID_RULES:
            av.append("not_" + key[3:])
        elif ("not_" + key) in AVOID_RULES:
            av.append("not_" + key)
    out["explicit_avoids"] = list(dict.fromkeys(av))

    shapes = []
    for s in _as_list(raw.get("frame_shape")):
        c = canonical_shape(s, vv)
        if c and c not in shapes:
            shapes.append(c)
    out["frame_shape"] = shapes
    colors = []
    for c in _as_list(raw.get("frame_color")):
        cc = canonical_color(c, vv)
        if cc and cc not in colors:
            colors.append(cc)
    out["frame_color"] = colors
    mats = []
    for m in _as_list(raw.get("frame_material")):
        cm = canonical_material(m, vv)
        if cm and cm not in mats:
            mats.append(cm)
    out["frame_material"] = mats
    rims = []
    for r in _as_list(raw.get("rim_type")):
        cr = canonical_rim(r, vv)
        if cr and cr not in rims:
            rims.append(cr)
    out["rim_type"] = rims

    out["continuous_targets"] = _sanitise_continuous(raw.get("continuous_targets"))

    up_raw = raw.get("user_patch") if isinstance(raw.get("user_patch"), dict) else {}
    up: dict[str, Any] = {}
    pin = str(up_raw.get("pincode") or "").strip()
    if _PIN_RE.match(pin):
        up["pincode"] = pin
    if isinstance(up_raw.get("city"), str) and up_raw["city"].strip():
        up["city"] = up_raw["city"].strip()[:40]
    if up_raw.get("rx_mode") in ("ZERO_POWER", "PRESCRIPTION"):
        up["rx_mode"] = up_raw["rx_mode"]
    if isinstance(up_raw.get("rx_values"), dict):
        up["rx_values"] = up_raw["rx_values"]
    if up_raw.get("budget_inr") is not None:
        try:
            b = int(float(up_raw["budget_inr"]))
            if 0 < b <= 100000:
                up["budget_inr"] = b
        except (TypeError, ValueError):
            pass
    if up_raw.get("deadline_days") is not None:
        try:
            d = int(float(up_raw["deadline_days"]))
            if 0 <= d <= 60:
                up["deadline_days"] = d
        except (TypeError, ValueError):
            pass
    if up_raw.get("delivery_flexible") is True:
        up["delivery_flexible"] = True
    sku = str(up_raw.get("selected_sku") or "").strip()
    if _SKU_RE.match(sku):
        up["selected_sku"] = sku
    if isinstance(up_raw.get("appearance"), dict):
        up["appearance"] = up_raw["appearance"]
    out["user_patch"] = up

    out["explicit_keeps"] = [k for k in _as_list(raw.get("explicit_keeps")) if k in _KEEP_KEYS]
    out["remove_filters"] = [
        k for k in _as_list(raw.get("remove_filters")) if k in _KEEP_KEYS]
    rv_raw = raw.get("remove_values") if isinstance(raw.get("remove_values"), dict) else {}
    rv: dict[str, list[str]] = {}
    for k, vals in rv_raw.items():
        if k not in _KEEP_KEYS:
            continue
        clean = [str(v).strip().lower() for v in _as_list(vals) if str(v).strip()]
        if clean:
            rv[k] = clean[:12]
    out["remove_values"] = rv
    cop = str(raw.get("cart_op") or "").strip().lower()
    if cop in _CART_OPS:
        out["cart_op"] = cop
    if raw.get("cart_qty") is not None:
        try:
            cq = int(float(raw["cart_qty"]))
            if 1 <= cq <= 10:
                out["cart_qty"] = cq
        except (TypeError, ValueError):
            pass
    out["cart_all"] = bool(raw.get("cart_all"))
    cs = raw.get("cart_selector")
    out["cart_selector"] = str(cs).strip()[:300] if isinstance(cs, str) and cs.strip() else None
    rs = raw.get("reply_summary")
    out["reply_summary"] = str(rs).strip()[:280] if isinstance(rs, str) and rs.strip() else None
    return out


# ---------------------------------------------------------------------------
# Hybrid scorer over catalogue rows (lexical + ontology + continuous + embed)
# ---------------------------------------------------------------------------
_STOPWORDS = {
    "a", "an", "the", "i", "me", "my", "we", "for", "to", "of", "and", "or",
    "with", "that", "this", "some", "something", "show", "want", "need",
    "like", "look", "looking", "frames", "frame", "glasses", "chashma",
    "please", "would", "could", "can", "you", "is", "are", "be", "it", "in",
    "on", "at", "but", "more", "less", "very", "too", "not", "no", "what",
    "which", "should", "wear", "wearing", "pair", "pairs", "give", "find",
    "best", "good", "nice", "new", "kind", "type", "style", "help", "helps",
    "have", "get", "make", "all", "day", "about", "just", "really", "am",
    "so", "if", "then", "than", "as", "by", "from", "up", "out", "do",
}


def tokenize(message: str) -> list[str]:
    toks = re.findall(r"[a-z0-9]+", (message or "").lower())
    return [t for t in toks if len(t) > 1 and t not in _STOPWORDS]


def _closeness(val: float | None, rng: dict | None, scale: float) -> float:
    if rng is None:
        return 0.5
    if val is None:
        return 0.25
    lo, hi = float(rng.get("min", 0.0)), float(rng.get("max", 0.0))
    if val < lo:
        return max(0.0, 1.0 - (lo - val) / max(scale, 1e-6))
    if val > hi:
        return max(0.0, 1.0 - (val - hi) / max(scale, 1e-6))
    return 1.0


def _lab_chroma(row: dict) -> float | None:
    lab = row.get("lab_primary")
    if isinstance(lab, str):
        try:
            lab = json.loads(lab)
        except Exception:
            lab = None
    if isinstance(lab, (list, tuple)) and len(lab) >= 3:
        try:
            return math.hypot(float(lab[1]), float(lab[2]))
        except (TypeError, ValueError):
            return None
    return None


def _row_text(row: dict) -> str:
    parts = [row.get("title") or "", row.get("brand") or "",
             row.get("model_name") or "", row.get("frame_shape") or "",
             row.get("frame_color") or "", row.get("frame_material") or "",
             row.get("frame_type") or "", row.get("shape_category") or ""]
    tags = row.get("style_tags") or []
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except Exception:
            tags = [tags]
    if isinstance(tags, (list, tuple)):
        parts.extend(str(t) for t in tags)
    al = row.get("multilingual_aliases")
    if al:
        parts.append(al if isinstance(al, str) else json.dumps(al, ensure_ascii=False))
    return " ".join(parts).lower()


def _rule_list(vector: dict, continuous: dict | None) -> list[dict]:
    return list(vector.get("avoid_rules") or [])


def apply_avoid_rules(row: dict, rules: list[dict]) -> tuple[bool, float]:
    """Returns (allowed, penalty). Hard exclusions return allowed=False."""
    if not rules:
        return True, 0.0
    fam = color_family_of_row(row)
    pastel = row_pastelness(row)
    chroma = _lab_chroma(row)
    rim = row.get("rim_thickness_mm")
    rim = float(rim) if isinstance(rim, (int, float)) else None
    material = str(row.get("frame_material") or "").lower()
    frame_type = str(row.get("frame_type") or "").lower()
    size = str(row.get("frame_size") or "").lower()
    width = row_frame_width(row)
    weight = row_weight_grams(row)
    transparent = bool(row.get("transparent_frame")) or fam == "transparent"
    penalty = 0.0

    for rule in rules:
        rid = rule.get("rule")
        if rid == "not_chunky":
            hard = rule.get("hard_max_rim_thickness", 5.2)
            if rim is not None and rim > hard:
                return False, 1.0
            if rim is not None and rim > rule.get("max_rim_thickness", 4.0):
                penalty += rule.get("penalty", 0.45)
            if rim is None or not row.get("measured_from_image"):
                penalty += rule.get("missing_geometry_penalty", 0.15)
        elif rid == "not_bright_pink":
            if fam == "pink":
                is_bright = pastel < rule.get("bright_pink_pastel_below", 0.38)
                if chroma is not None and chroma >= rule.get("bright_pink_chroma_min", 26.0):
                    is_bright = True
                if is_bright:
                    return False, 1.0
        elif rid == "not_completely_clear":
            if transparent and pastel < rule.get("clear_pastel_below", 0.42):
                if chroma is None or chroma < rule.get("clear_chroma_below", 8.0):
                    return False, 1.0
        elif rid == "not_metal":
            excl = {m.lower() for m in rule.get("exclude_materials") or []}
            if material in excl:
                return False, 1.0
        elif rid == "not_heavy":
            hard = rule.get("hard_max_rim_thickness", 4.6)
            if rim is not None and rim > hard:
                return False, 1.0
            if rim is not None and rim > rule.get("max_rim_thickness", 3.6):
                penalty += rule.get("penalty", 0.55)
            if weight > rule.get("max_weight_grams", 23.5):
                penalty += 0.35
        elif rid == "not_rimless":
            if frame_type in {r.lower() for r in rule.get("exclude_rim_types") or []}:
                return False, 1.0
        elif rid == "not_oversized":
            if size in {s.lower() for s in rule.get("exclude_sizes") or []}:
                return False, 1.0
            if width is not None and width > rule.get("max_frame_width_mm", 146.0):
                penalty += rule.get("penalty", 0.8)
        elif rid == "not_kiddish":
            if fam in set(rule.get("playful_colors") or []) and pastel < rule.get(
                    "playful_pastel_below", 0.34):
                penalty += rule.get("penalty", 0.5)
        elif rid == "not_flashy":
            if chroma is not None and chroma >= rule.get("flashy_min_chroma", 34.0):
                if fam in set(rule.get("flashy_colors") or []):
                    penalty += rule.get("flashy_chroma_weight", 0.45)
    return True, penalty


_FACE_SHAPE_TO_SHAPES = {
    "round": {"square", "rectangle", "geometric"},
    "square": {"round", "oval", "cat-eye"},
    "oval": {"rectangle", "round", "cat-eye", "geometric"},
    "heart": {"round", "aviator", "oval", "cat-eye"},
    "diamond": {"cat-eye", "oval", "round", "clubmaster"},
    "oblong": {"square", "aviator", "rectangle", "clubmaster"},
    "long": {"square", "aviator", "rectangle"},
    "triangle": {"cat-eye", "round", "aviator"},
}
_COMPLEXION_TO_COLORS = {
    "fair": {"tortoise", "pink", "transparent", "blue", "gold"},
    "light": {"tortoise", "pink", "transparent", "gold"},
    "medium": {"brown", "tortoise", "gold", "black"},
    "wheatish": {"brown", "tortoise", "gold", "black"},
    "olive": {"brown", "gold", "green", "tortoise"},
    "dusky": {"gold", "black", "red", "silver"},
    "deep": {"gold", "black", "silver", "transparent"},
    "dark": {"gold", "black", "silver", "transparent"},
}


def _appearance_boost(row: dict, appearance: dict | None) -> tuple[float, list[str]]:
    if not isinstance(appearance, dict):
        return 0.0, []
    boost = 0.0
    reasons: list[str] = []
    shape = row_shape(row)
    fam = color_family_of_row(row)
    face = str(appearance.get("face_shape") or appearance.get("face_type") or "").lower()
    for key, shapes in _FACE_SHAPE_TO_SHAPES.items():
        if key in face and shape in shapes:
            boost += 0.05
            reasons.append(f"Flatters {face} face")
            break
    tone = str(appearance.get("skin_tone") or appearance.get("complexion")
               or appearance.get("undertone") or "").lower()
    for key, fams in _COMPLEXION_TO_COLORS.items():
        if key in tone and fam in fams:
            boost += 0.035
            reasons.append(f"Suits {key} skin tone")
            break
    width = row_frame_width(row)
    hint = str(appearance.get("frame_size") or appearance.get("face_width") or "").lower()
    if width is not None:
        if any(w in hint for w in ("narrow", "small", "petite")) and width <= 135:
            boost += 0.03
            reasons.append("Fits a narrower face")
        elif any(w in hint for w in ("wide", "broad", "large")) and width >= 138:
            boost += 0.03
            reasons.append("Fits a broader face")
    return boost, reasons


def score_row(row: dict, vector: dict, continuous: dict | None = None,
              message_terms: list[str] | None = None,
              appearance: dict | None = None,
              query_embedding: list[float] | None = None) -> tuple[float, list[str]]:
    """Hybrid score in 0..1 for one catalogue row, plus short reason labels."""
    continuous = continuous or {}
    rules = vector.get("avoid_rules") or []
    allowed, penalty = apply_avoid_rules(row, rules)
    if not allowed:
        return -1.0, []

    shape = row_shape(row)
    fam = color_family_of_row(row)
    material = str(row.get("frame_material") or "").lower()
    rim_type = str(row.get("frame_type") or "").lower()
    finish = str(row.get("finish_type") or "glossy").lower()
    pastel = row_pastelness(row)
    alpha = row_alpha(row)
    rim = row.get("rim_thickness_mm")
    rim = float(rim) if isinstance(rim, (int, float)) else None
    superell = row_superellipse(row)
    aspect = row_aspect(row)
    width = row_frame_width(row)
    bridge = row_bridge(row)
    weight = row_weight_grams(row)

    # weighted average over active components: (weight, value, reason or None)
    comps: list[tuple[float, float, str | None]] = [(0.5, 0.5, None)]
    shp = vector.get("shape_scores") or {}
    if shp:
        w = float(shp.get(shape, 0.0))
        comps.append((0.24, w, f"{shape.title()} shape" if w >= 0.5 else None))
    fams = vector.get("color_families") or {}
    if fams:
        w = float(fams.get(fam, 0.0))
        comps.append((0.22, w, f"{(row.get('frame_color') or fam).title()} tone" if w >= 0.5 else None))
    mats = vector.get("materials") or {}
    if mats:
        w = float(mats.get(material, 0.0))
        if w == 0.0 and "metal" in mats and material in METAL_MATERIALS:
            w = 0.9 * float(mats["metal"])
        elif w == 0.0 and "acetate" in mats and "acetate" in material:
            w = float(mats["acetate"])
        comps.append((0.07, w, f"{row.get('frame_material')} frame" if w >= 0.5 else None))
    rims = vector.get("rim_types") or {}
    if rims:
        w = float(rims.get(rim_type, 0.0))
        comps.append((0.07, w, f"{row.get('frame_type')}" if w >= 0.5 else None))
    fins = vector.get("finish") or {}
    if fins:
        w = float(fins.get(finish, 0.0))
        comps.append((0.05, w, f"{finish.replace('_', ' ')} finish" if w >= 0.5 else None))

    # continuous targets: ontology vector defaults merged with per-turn targets
    sup_rng = continuous.get("superellipse_n") or vector.get("target_superellipse_n")
    if sup_rng:
        v = _closeness(superell, sup_rng, 1.4)
        comps.append((0.15, v, "Balanced round-square shape" if v >= 0.85 else None))
    rim_rng = continuous.get("rim_thickness_mm") or vector.get("target_rim_thickness")
    if rim_rng:
        v = _closeness(rim, rim_rng, 2.2) if rim is not None else 0.25
        comps.append((0.13, v, "Thin rim" if v >= 0.85 and rim is not None and rim <= 2.0 else None))
    alpha_rng = None
    if continuous.get("frame_alpha"):
        alpha_rng = _norm_range(continuous.get("frame_alpha"))
    elif continuous.get("alpha_range"):
        alpha_rng = _norm_range(continuous.get("alpha_range"))
    elif vector.get("target_alpha"):
        alpha_rng = vector.get("target_alpha")
    if alpha_rng:
        v = _closeness(alpha, alpha_rng, 0.45)
        comps.append((0.16, v, "Translucent finish" if v >= 0.8 and alpha < 0.8 else None))

    pastel_min = continuous.get("pastel_min")
    pastel_rng = None
    if isinstance(continuous.get("pastel_intensity"), dict):
        pastel_rng = _norm_range(continuous.get("pastel_intensity"))
    elif vector.get("target_pastelness"):
        pastel_rng = vector.get("target_pastelness")
    if pastel_min is not None:
        v = 1.0 if pastel >= float(pastel_min) else max(0.0, 1.0 - (float(pastel_min) - pastel) / 0.45)
        comps.append((0.14, v, "Soft pastel tone" if v >= 0.9 else None))
    elif pastel_rng:
        v = _closeness(pastel, pastel_rng, 0.4)
        comps.append((0.10, v, None))

    fam_target = continuous.get("color_family")
    if fam_target and not fams:
        v = 1.0 if fam == fam_target else 0.15
        if v == 1.0 and pastel_min is not None and pastel < float(pastel_min):
            v = 0.55
        comps.append((0.26, v, f"{(row.get('frame_color') or fam).title()} tone" if v >= 0.9 else None))

    asp_rng = continuous.get("aspect_ratio") or vector.get("target_aspect_ratio")
    if asp_rng:
        v = _closeness(aspect, asp_rng, 0.35)
        comps.append((0.10, v, "Taller lens" if v >= 0.85 else None))
    width_rng = continuous.get("frame_width_mm") or vector.get("target_frame_width_mm")
    if width_rng:
        v = _closeness(width, width_rng, 28.0)
        comps.append((0.10, v, None))
    bridge_rng = continuous.get("bridge_mm") or vector.get("target_bridge_mm")
    if bridge_rng:
        v = _closeness(bridge, bridge_rng, 6.0)
        comps.append((0.08, v, None))
    weight_rng = continuous.get("weight_grams") or vector.get("target_weight_grams")
    if weight_rng:
        v = _closeness(weight, weight_rng, 6.0)
        comps.append((0.10, v, "Lightweight" if v >= 0.85 else None))

    bias = float(vector.get("price_bias") or 0.0)
    if bias > 0:
        price = float(row.get("price_paise") or 0)
        v = max(0.0, min(1.0, 1.0 - (price - 30000.0) / 470000.0))
        comps.append((0.06 * bias, v, None))

    terms = message_terms or []
    if terms:
        hay = _row_text(row)
        hits = sum(1 for t in terms if t in hay)
        v = min(1.0, hits / max(1, min(len(terms), 5)))
        comps.append((0.12, v, None))

    tags = vector.get("boost_tags") or []
    if tags:
        hay = _row_text(row)
        hits = sum(1 for t in tags if t.lower() in hay)
        v = min(1.0, hits / max(1, min(len(tags), 4)))
        comps.append((0.07, v, None))

    emb = row.get("embedding")
    if query_embedding and isinstance(emb, (list, tuple)) and len(emb) == len(query_embedding):
        dot = sum(float(a) * float(b) for a, b in zip(emb, query_embedding))
        na = math.sqrt(sum(float(x) ** 2 for x in emb)) or 1.0
        nb = math.sqrt(sum(float(x) ** 2 for x in query_embedding)) or 1.0
        cos = dot / (na * nb)
        comps.append((0.10, max(0.0, min(1.0, (cos + 1.0) / 2.0)), None))

    tw = sum(c[0] for c in comps)
    score = sum(c[0] * c[1] for c in comps) / tw if tw else 0.0
    score -= penalty

    boost, app_reasons = _appearance_boost(row, appearance)
    score += boost
    score = max(0.0, min(0.985, score))

    reasons: list[str] = []
    for c in comps:
        if c[2] and c[2] not in reasons:
            reasons.append(c[2])
    for r in app_reasons:
        if r not in reasons:
            reasons.append(r)
    if row.get("atp_qty", 1):
        reasons.append("In stock")
    return score, reasons[:4]


def _cosine_centroid(rows: list[dict]) -> list[float] | None:
    vecs = [r["embedding"] for r in rows
            if isinstance(r.get("embedding"), (list, tuple)) and r["embedding"]]
    if not vecs:
        return None
    dim = len(vecs[0])
    acc = [0.0] * dim
    n = 0
    for v in vecs:
        if len(v) != dim:
            continue
        n += 1
        for i, x in enumerate(v):
            acc[i] += float(x)
    if not n:
        return None
    return [x / n for x in acc]


def rank_rows(rows: list[dict], vector: dict, continuous: dict | None = None,
              message: str = "", appearance: dict | None = None,
              require_in_stock: bool = True, limit: int = 10,
              reference_embedding: list[float] | None = None) -> list[dict]:
    """Rank catalogue rows by hybrid score, hard-filtering out-of-stock rows
    when require_in_stock. Adds match_pct and explanation to each result."""
    terms = tokenize(message)
    pool = []
    for r in rows:
        if require_in_stock and int(r.get("atp_qty") or 0) <= 0:
            continue
        pool.append(r)
    if not pool:
        return []
    q_emb = reference_embedding
    if q_emb is None:
        # first pass without embedding to pick a semantic cluster centre
        scored = []
        for r in pool:
            s, _ = score_row(r, vector, continuous, terms, appearance, None)
            if s >= 0:
                scored.append((s, r))
        scored.sort(key=lambda sr: -sr[0])
        q_emb = _cosine_centroid([r for _, r in scored[:25]])
    out = []
    for r in pool:
        s, reasons = score_row(r, vector, continuous, terms, appearance, q_emb)
        if s < 0:
            continue
        item = dict(r)
        item["_match_score"] = round(s, 4)
        item["match_pct"] = int(round(max(42.0, min(98.0, s * 100.0))))
        item["explanation"] = " · ".join(reasons)
        item["_reasons"] = reasons
        out.append(item)
    out.sort(key=lambda r: (-r["_match_score"], r.get("price_paise") or 0, r["sku_id"]))
    return out[:int(limit)]
