#!/usr/bin/env python3
"""Build the try-on / search frame catalogue for all 757 catalog SKUs.

For every SKU in `catalog`:
  1. download the front + side Lenskart product photo (cached in .cache/lenskart)
  2. segment the front photo -> 1200x600 cutout PNG + lens-mask PNG, lens ellipses
  3. measure geometry / colours / temple tone from the images (db/frame_image.py)
  4. assemble the full catalog.json-shaped record (same schema as the 59 frames)
  5. upsert into Supabase: frame_profiles, frame_lenses, frame_assets,
     frame_geometry, frame_search_factors, frame_temples (db/schema.sql)

Usage:
  python db/build_frame_catalog.py                 # all 757
  python db/build_frame_catalog.py --limit 20      # smoke test
  python db/build_frame_catalog.py --only SYN-P... # one SKU
  python db/build_frame_catalog.py --no-db         # write assets + print summary only
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import io
import json
import os
import re
import statistics
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx
import numpy as np
import psycopg
from PIL import Image
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db import frame_image as fi  # noqa: E402

ASSETS_REL = "frontend/public/frames"
CACHE_DIR = ROOT / ".cache" / "lenskart"
SOURCE_LABEL = "odin-practice-catalog + lenskart-product-photo"
CUTOUT_WEBP_WIDTH = 900
CUTOUT_WEBP_QUALITY = 80


def save_cutout(canvas: Image.Image, path: Path) -> None:
    """Save a frame cutout as WebP at 900px wide (~5x smaller than the 1200px PNG)."""
    if canvas.width > CUTOUT_WEBP_WIDTH:
        height = round(canvas.height * CUTOUT_WEBP_WIDTH / canvas.width)
        canvas = canvas.resize((CUTOUT_WEBP_WIDTH, height), Image.LANCZOS)
    canvas.save(path, "WEBP", quality=CUTOUT_WEBP_QUALITY, method=4)


# ---------------------------------------------------------------------------
# environment + db helpers
# ---------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------
# attribute helpers
# ---------------------------------------------------------------------------
def material_family(frame_material: str, temple_material: str) -> str:
    a = (frame_material or "").lower()
    t = (temple_material or "").lower()
    if "tr90" in a + t or "ultem" in a + t:
        return "tr90"
    if "titanium" in a + t:
        return "titanium"
    if "acetate" in a and (("steel" in t) or ("metal" in t) or ("titanium" in t)):
        return "mixed_acetate_metal"
    if "acetate" in a or "acetate" in t:
        return "acetate"
    if "stainless" in a + t or "steel" in a + t:
        return "stainless_steel"
    if "polycarbonate" in a or a == "pc" or "polycarbonate" in t or t == "pc":
        return "polycarbonate"
    if "metal" in a + t or "wire" in a + t or "monel" in a + t:
        return "metal"
    if "g850" in a or "nxt" in t:
        return "acetate"
    return "other"


def finish_for(mat_fam: str) -> str:
    if mat_fam in ("acetate", "mixed_acetate_metal"):
        return "glossy"
    if mat_fam == "tr90":
        return "matte"
    if mat_fam in ("stainless_steel", "metal", "titanium"):
        return "polished_metallic"
    if mat_fam == "polycarbonate":
        return "glossy"
    return "glossy"


def material_family_label(mat_fam: str) -> str:
    return {
        "acetate": "acetate", "mixed_acetate_metal": "acetate metal", "tr90": "tr90",
        "stainless_steel": "stainless steel", "metal": "metal", "titanium": "titanium",
        "polycarbonate": "polycarbonate",
    }.get(mat_fam, mat_fam.replace("_", " "))


def weight_group(wt: float) -> str:
    if wt < 16:
        return "Light"
    if wt < 22:
        return "Average"
    return "Heavy"


def classification_title(cls: str) -> str:
    return "Sunglasses" if (cls or "").lower() == "sunglasses" else "Eyeglasses"


def _temple_metal(temple_material: str, hexv: str, pattern: str | None) -> bool:
    if re.search(r"steel|metal|titanium|monel|wire", temple_material or "", re.I):
        return True
    return pattern == "metal"


def _to_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# image download
# ---------------------------------------------------------------------------
def cache_path(url: str, prefix: str) -> Path:
    name = os.path.basename(url.split("?")[0]) or hashlib.sha1(url.encode()).hexdigest()
    if not re.search(r"\.(jpe?g|png|webp)$", name, re.I):
        name += ".jpg"
    return CACHE_DIR / f"{prefix}_{name}"


def fetch_image(url: str, prefix: str, client: httpx.Client) -> Path | None:
    if not url:
        return None
    path = cache_path(url, prefix)
    if path.exists() and path.stat().st_size > 100:
        return path
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    last_err = None
    for attempt in range(3):
        try:
            tmp = path.with_suffix(path.suffix + ".part")
            res = subprocess.run(
                ["curl", "-fsSL", "--http1.1", "--max-time", "40", "-A", "Mozilla/5.0", "-o", str(tmp),
                 url.replace(" ", "%20")],
                capture_output=True, text=True,
            )
            if res.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 100:
                raise RuntimeError(res.stderr.strip()[:200] or "empty image")
            tmp.replace(path)
            return path
        except Exception as e:  # retry with a short backoff
            last_err = e
            time.sleep(0.8 * (attempt + 1))
    print(f"  download failed {url}: {last_err}", file=sys.stderr, flush=True)
    return None


def load_rgb(path: Path) -> np.ndarray | None:
    try:
        return np.asarray(Image.open(path).convert("RGB")).astype(np.float32)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# record assembly
# ---------------------------------------------------------------------------
def _estimate_dims(raw: dict, frame_size: str, shape: str, geo_regions: list[dict],
                   lens_source: str, measured_aspect: float | None) -> tuple[dict, list[str]]:
    inferred: list[str] = []
    size_key = (frame_size or "").strip().lower()
    skey = shape
    pr = fi.SHAPE_PRIORS.get(skey, fi.SHAPE_PRIORS["square"])

    def num(v):
        try:
            x = float(v)
            return x if x > 0 else None
        except Exception:
            return None

    fw = num(raw.get("catalog_frame_width_mm"))
    if fw is None:
        fw = fi.FRAME_SIZE_WIDTH_MM.get(size_key, pr[4])
        inferred.append("physical_dimensions.frame_width_mm")
    lw = num(raw.get("catalog_lens_width_mm"))
    br = num(raw.get("catalog_bridge_mm"))
    tl = num(raw.get("catalog_temple_length_mm"))
    # measured ratios from the lens ellipses on the 1200x600 canvas
    if geo_regions and len(geo_regions) >= 2:
        left, right = sorted(geo_regions, key=lambda r: r["cx"])[:2]
        lens_px = right["rx"] * 2 * fi.OUT_W
        gap_px = ((right["cx"] - right["rx"]) - (left["cx"] + left["rx"])) * fi.OUT_W
        lens_ratio = max(0.26, min(0.45, lens_px / fi.FRAME_WIDTH_PX))
        bridge_ratio = max(0.08, min(0.24, gap_px / fi.FRAME_WIDTH_PX))
        aspect = right["rx"] * fi.OUT_W / max(1e-6, right["ry"] * fi.OUT_H)
    else:
        lens_ratio = pr[0] / pr[4]
        bridge_ratio = pr[2] / pr[4]
        aspect = pr[0] / max(1, pr[1])
    if lw is None:
        lw = round(fw * lens_ratio)
        inferred.append("physical_dimensions.lens_width_mm")
    if br is None:
        br = round(fw * bridge_ratio)
        inferred.append("physical_dimensions.bridge_width_mm")
    if tl is None:
        tl = fi.FRAME_SIZE_TEMPLE_MM.get(size_key, pr[3])
        inferred.append("physical_dimensions.temple_length_mm")
    aspect_use = measured_aspect or aspect
    lh = round(lw / max(0.55, min(1.6, aspect_use)))
    lh = int(max(22, min(58, lh)))
    inferred.append("physical_dimensions.lens_height_mm")
    # weight: shape prior adjusted by material, rim, size
    return {
        "frame_width_mm": int(round(fw)),
        "lens_width_mm": int(round(lw)),
        "bridge_width_mm": int(round(br)),
        "temple_length_mm": int(round(tl)),
        "lens_height_mm": int(lh),
        "aspect_ratio": round(aspect_use, 3),
    }, inferred


def _estimate_weight(skey: str, mat_fam: str, rim_type: str, frame_size: str) -> float:
    pr = fi.SHAPE_PRIORS.get(skey, fi.SHAPE_PRIORS["square"])
    wt = float(pr[5])
    if mat_fam in ("acetate", "mixed_acetate_metal"):
        wt += 2
    elif mat_fam in ("tr90", "titanium"):
        wt -= 2
    if rim_type == "Full Rim":
        wt += 2
    elif rim_type == "Rimless":
        wt -= 1
    size_key = (frame_size or "").lower()
    if "narrow" in size_key:
        wt -= 2
    if "wide" in size_key:
        wt += 2
    return round(max(8.0, min(38.0, wt)), 1)


def _pd_fit(lw: int, br: int, tl: int, fw: int) -> tuple[int, int]:
    source_pd = lw + br + 1.5
    min_pd = int(round(source_pd + 8))
    max_pd = int(round(min_pd + max(12, (fw - 130) * 2 + 10)))
    return min_pd, max_pd


def _rx_compat(rim_type: str, lens_width_mm: float, weight_grams: float) -> dict:
    return {
        "single_vision": {"supported": True, "max_sphere_d": 8.0, "max_cylinder_d": 4.0, "min_lens_index": 1.5},
        "bifocal_progressive": {"supported": rim_type != "Rimless", "max_sphere_d": 6.0, "max_cylinder_d": 3.0, "min_lens_index": 1.6},
        "high_index": {"supported": True, "recommended_above_d": 6.0, "note": "Wide frames fit high-index lenses better" if rim_type != "Rimless" else "Rimless suits thin high-index lenses"},
        "inferred": True,
        "basis": "rim type + lens width + weight heuristic (59-frame catalogue rules)",
    }


def _hedge_intervals(fw: int, wt: float, past: float, aspect: float, rim_thickness: float | None) -> dict:
    thick = rim_thickness or 2.6
    return {
        "frame_width_mm": {"unit": "mm", "interval": [fw - 4, fw + 4]},
        "weight_grams": {"unit": "g", "interval": [max(6, round(wt - 4, 1)), round(wt + 4, 1)]},
        "pastelness": {"unit": "0-1", "interval": [round(max(0.0, past - 0.15), 2), round(min(1.0, past + 0.15), 2)]},
        "aspect_ratio": {"unit": "w/h", "interval": [round(aspect - 0.18, 2), round(aspect + 0.18, 2)]},
        "rim_thickness_mm": {"unit": "mm", "interval": [round(max(0.6, thick - 0.8), 2), round(thick + 0.8, 2)]},
        "note": "hedge tolerance around the measured/derived value used for soft queries",
    }


def _aliases(color_name: str, skey: str, rim_type: str, mat_fam: str, is_sun: bool, gender: str) -> dict:
    shape_words = skey.replace("-", " ")
    base = [color_name.lower(), shape_words]
    en = [
        f"{color_name} {shape_words} glasses",
        f"{rim_type.lower()} {material_family_label(mat_fam)} {shape_words} frame",
        f"{color_name} {shape_words} {material_family_label(mat_fam)} {rim_type.lower()} frame",
    ]
    if is_sun:
        en.append(f"{color_name} {shape_words} sunglasses")
    if gender:
        en.append(f"{shape_words} glasses for {gender.lower()}")
    return {
        "en": sorted(set(en)),
        "tokens": sorted(set(base + [rim_type.lower(), material_family_label(mat_fam)] + (["sunglasses"] if is_sun else []))),
    }


def build_tags(skey: str, rim_type: str, mat_fam: str, past: float, transparent: bool,
               finish: str, is_sun: bool, gender: str, fw: int, wt: float, color_name: str) -> list[str]:
    tags = [skey.replace("-", " "), rim_type.lower(), material_family_label(mat_fam)]
    if past >= 0.6:
        tags.append("pastel")
    if transparent:
        tags.append("transparent")
    if finish:
        tags.append(finish)
    if is_sun:
        tags.append("sunglasses")
        tags.append("uv400")
    if fw >= 145:
        tags.append("wide frame")
    elif fw <= 132:
        tags.append("narrow frame")
    if wt <= 16:
        tags.append("lightweight")
    if past < 0.45:
        tags.append("bold")
    if gender:
        tags.append(gender.lower())
    col = (color_name or "").lower()
    if col and col not in tags:
        tags.append(col)
    return list(dict.fromkeys(tags))


def render_fallback_cutout(lens_regions: list[dict], skey: str, rim_type: str, color_hex: str):
    """Draw a clean frame-front cutout from stored dimensions when no product photo is reachable."""
    from PIL import Image, ImageDraw

    bw, bh, ss = 1200, 600, 2
    w, h = bw * ss, bh * ss
    col = tuple(int(color_hex.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    rimless = "rimless" in rim_type.lower()
    stroke = (9 if rimless else 22) * ss
    fill = (255, 255, 255, 16)
    boxes = []
    for r in sorted(lens_regions, key=lambda e: e["cx"]):
        box = [int((r["cx"] - r["rx"]) * w), int((r["cy"] - r["ry"]) * h),
               int((r["cx"] + r["rx"]) * w), int((r["cy"] + r["ry"]) * h)]
        boxes.append((box, r))
        if skey in ("round", "oval", "aviator", "cat-eye"):
            d.ellipse(box, fill=fill, outline=col + (238,), width=stroke)
        else:
            radius = int(min(box[2] - box[0], box[3] - box[1]) * (0.34 if skey == "geometric" else 0.42))
            d.rounded_rectangle(box, radius=radius, fill=fill, outline=col + (238,), width=stroke)
    (lb, lr), (rb, rr) = boxes
    by = int((lr["cy"] - lr["ry"] * 0.14) * h)
    d.rounded_rectangle([lb[2] - 4 * ss, by - 6 * ss, rb[0] + 4 * ss, by + 6 * ss], radius=6 * ss, fill=col + (238,))
    for r, outer_left in ((lr, True), (rr, False)):
        ex = lb[0] if outer_left else rb[2]
        x0, x1 = (ex - 24 * ss, ex + 10 * ss) if outer_left else (ex - 10 * ss, ex + 24 * ss)
        d.rounded_rectangle([x0, by - 7 * ss, x1, by + 7 * ss], radius=6 * ss, fill=col + (238,))
    pad_y0, pad_y1 = int((lr["cy"] + lr["ry"] * 0.1) * h), int((lr["cy"] + lr["ry"] * 0.45) * h)
    for cx in (lb[2] - 8 * ss, rb[0] + 8 * ss):
        d.ellipse([cx - 8 * ss, pad_y0, cx + 8 * ss, pad_y1], fill=(240, 230, 225, 150))
    return img.resize((bw, bh), Image.Resampling.LANCZOS)


def extract_one(prod: dict, assets_dir: Path, client: httpx.Client, ts_iso: str) -> dict:
    """Run the whole pipeline for one SKU (thread worker)."""
    sku = prod["sku_id"]
    raw = prod.get("raw") or {}
    title = prod.get("title") or raw.get("product_name") or sku
    brand = prod.get("brand") or raw.get("brand_name") or "Lenskart"
    shape_raw = prod.get("frame_shape") or ""
    skey = fi.shape_key(shape_raw, title)
    shape_title = (shape_raw or skey).strip()
    rim_type = (prod.get("frame_type") or "Full Rim").strip()
    frame_material = prod.get("frame_material") or raw.get("frame_material") or ""
    temple_material = raw.get("temple_material") or frame_material
    mat_fam = material_family(frame_material, temple_material)
    frame_color = (prod.get("frame_color") or raw.get("frame_color") or "").strip() or "Black"
    frame_size = (prod.get("frame_size") or "").strip()
    gender = (prod.get("product_gender") or "Unisex").strip()
    classification = (prod.get("classification") or "eyeframe").strip()
    is_sun = classification.lower() == "sunglasses"
    model_name = (prod.get("model_name") or raw.get("model_name") or "").strip()
    front_url = (prod.get("image_url") or raw.get("image_url") or "").strip()
    side_url = (prod.get("side_image_url") or raw.get("side_image_url") or "").strip()
    collection = (raw.get("collection_group") or "").strip() or None
    price_paise = prod.get("price_paise")
    mrp_paise = prod.get("market_price_paise")
    price = int(round((price_paise or 0) / 100)) or None
    mrp = int(round((mrp_paise or 0) / 100)) or None
    discount_pct = int(round((1 - price / mrp) * 100)) if price and mrp and mrp > price else 0
    stock_count = int(prod.get("stock_count") or 0)
    in_stock = stock_count > 0
    stock_badge = ("Out of stock" if not in_stock else
                   (f"Low stock · {stock_count} units" if stock_count <= 5 else f"In stock · {stock_count} units"))
    inferred: list[str] = []

    # ---- images -----------------------------------------------------------
    front_path = fetch_image(front_url, "front", client)
    side_path = fetch_image(side_url, "side", client)
    front_rgb = load_rgb(front_path) if front_path else None
    side_rgb = load_rgb(side_path) if side_path else None
    front_sha = hashlib.sha256(front_path.read_bytes()).hexdigest() if front_path else None
    side_sha = hashlib.sha256(side_path.read_bytes()).hexdigest() if side_path else None

    cutout_rel = f"/frames/{sku}.webp"
    mask_rel = f"/frames/{sku}-mask.png"
    geometry = {"ok": False}
    lens_regions_canvas: list[dict] = []
    lens_source = "prior"
    lens_mode = "none"
    view_angle = "unknown"
    norm_info: dict = {}
    frame_col = {"hex": None, "alpha": None, "coverage": 0.0}
    lens_tint = {"hex": "#ffffff" if not is_sun else None, "alpha": 0.0, "sampled": False}
    src_regions: list[tuple[float, float, float, float]] = []
    fallback_cutout = False
    if front_rgb is not None:
        rgba, src_regions, lens_mode = fi.segment_front(front_rgb)
        canvas, lens_regions_canvas, lens_source, norm_info = fi.normalize_cutout(rgba, src_regions, skey)
        frame_col = fi.sample_frame_color(canvas)
        lens_tint = fi.sample_lens_tint(front_rgb, src_regions, is_sun)
        mask_im = fi.lens_mask_image(lens_regions_canvas)
        assets_dir.mkdir(parents=True, exist_ok=True)
        save_cutout(canvas, assets_dir / f"{sku}.webp")
        mask_im.save(assets_dir / f"{sku}-mask.png", optimize=True)
        # view classification from the detected lens pair
        if lens_source == "measured" and len(lens_regions_canvas) >= 2:
            l, r = sorted(lens_regions_canvas, key=lambda e: e["cx"])[:2]
            rx_ratio = max(l["rx"], r["rx"]) / max(1e-6, min(l["rx"], r["rx"]))
            ry_ratio = max(l["ry"], r["ry"]) / max(1e-6, min(l["ry"], r["ry"]))
            sym = abs((l["cx"] + r["cx"]) - 1.0)
            view_angle = "front" if (rx_ratio < 1.3 and ry_ratio < 1.3 and sym < 0.10) else "angled"
        elif lens_mode == "edges":
            view_angle = "angled"
        else:
            # side shots have a small front relative to a long unfolded temple
            ys, xs = np.nonzero(rgba[:, :, 3] >= 96)
            if len(xs):
                bw = xs.max() - xs.min() + 1
                bh = ys.max() - ys.min() + 1
                view_angle = "side" if bh / max(1, bw) > 0.55 else "angled"
            else:
                view_angle = "unknown"
        if lens_source != "measured":
            inferred.extend(["geometry.lens_regions", "geometry.superellipse_n", "geometry.aspect_ratio",
                             "geometry.upsweep_deg", "geometry.contour_embedding"])
    else:
        dx, rx, ry, cy = fi.LENS_PRIORS.get(skey, fi.LENS_PRIORS["square"])
        lens_regions_canvas = [
            {"cx": 0.5 - dx, "cy": cy, "rx": rx, "ry": ry},
            {"cx": 0.5 + dx, "cy": cy, "rx": rx, "ry": ry},
        ]
        lens_source = "prior"
        lens_mode = "none"
        fallback_cutout = True
        inferred.extend(["image.cutout", "image.lens_mask", "geometry.lens_regions",
                         "geometry.superellipse_n", "geometry.aspect_ratio", "geometry.upsweep_deg",
                         "geometry.contour_embedding"])

    # ---- colours ----------------------------------------------------------
    color_hex_name, color_pattern = fi.tone_for(frame_color)
    color_hex_measured = frame_col.get("hex")
    if color_hex_measured:
        color_hex = color_hex_measured
        color_hex_source = "measured-from-front-image"
    else:
        color_hex = color_hex_name
        color_hex_source = "color-name"
        inferred.append("frame_attributes.color_hex")
    if fallback_cutout:
        canvas = render_fallback_cutout(lens_regions_canvas, skey, rim_type, color_hex)
        assets_dir.mkdir(parents=True, exist_ok=True)
        save_cutout(canvas, assets_dir / f"{sku}.webp")
        fi.lens_mask_image(lens_regions_canvas).save(assets_dir / f"{sku}-mask.png", optimize=True)
    frame_alpha_measured = frame_col.get("alpha")
    transparent_by_name = bool(re.search(r"transparent|crystal|clear", frame_color, re.I))
    if frame_alpha_measured is not None:
        frame_alpha = round(max(0.35, min(1.0, frame_alpha_measured * 1.1)), 2)
    else:
        frame_alpha = 0.62 if transparent_by_name else (0.9 if mat_fam == "tr90" else 1.0)
        inferred.append("optics.transparency_and_alpha_ratio.frame_material_alpha")
    transparent_frame = transparent_by_name or (frame_alpha_measured is not None and frame_alpha_measured < 0.86)
    past, pastel_label = fi.pastelness_of(color_hex, frame_color)

    # temple colour: sample side photo ear-hook ends, cross-check with name tone
    temple_hex_measured = fi.sample_temple_photo(side_rgb) if side_rgb is not None else None
    expected_temple_hex, temple_pattern = fi.tone_for(frame_color)
    if temple_hex_measured and fi.agrees(temple_hex_measured, expected_temple_hex):
        temple_hex = temple_hex_measured
        temple_color_source = "side-photo"
        temple_note = f"sampled from side product photo (agrees with {frame_color})"
    else:
        temple_hex = expected_temple_hex
        temple_color_source = "color-name"
        temple_note = f"temple colour derived from catalogue colour name {frame_color}"
        if temple_hex_measured:
            temple_note += f"; side photo sample {temple_hex_measured} did not agree"
            inferred.append("frame_attributes.temple_color_hex")
    if temple_pattern is None:
        temple_pattern = "metal" if _temple_metal(temple_material, temple_hex, None) else (
            "tortoise" if re.search(r"tort|demi", frame_color, re.I) else None)

    # lens colour + tint
    lens_hex = lens_tint.get("hex")
    lens_tint_alpha = float(lens_tint.get("alpha") or 0.0) if is_sun else 0.0
    if is_sun and lens_hex:
        # nearest named lens tint
        lab_l = fi.hex_to_lab(lens_hex)
        best = min(fi.LENS_COLOR_HEX.items(), key=lambda kv: fi.delta_e(lab_l, fi.hex_to_lab(kv[1])))
        lens_color = best[0].capitalize()
        lens_hex_use = lens_hex
    else:
        lens_color = "Clear"
        lens_hex_use = "#ffffff"
    if is_sun and not lens_tint.get("sampled"):
        lens_tint_alpha = 0.65
        inferred.append("frame_attributes.lens_tint_alpha")

    # ---- geometry + dimensions -------------------------------------------
    prelim, dim_inf = _estimate_dims(raw, frame_size, skey, lens_regions_canvas, lens_source, None)
    inferred.extend(dim_inf)
    if front_rgb is not None:
        geometry = fi.measure_cutout(canvas, lens_regions_canvas, float(prelim["frame_width_mm"]))
    measured_aspect = geometry.get("aspect_ratio") if geometry.get("ok") else None
    dims, dim_inf2 = _estimate_dims(raw, frame_size, skey, lens_regions_canvas, lens_source, measured_aspect)
    # drop duplicated inferred entries
    inferred = list(dict.fromkeys(inferred + dim_inf2))
    fw = dims["frame_width_mm"]; lw = dims["lens_width_mm"]; br = dims["bridge_width_mm"]
    tl = dims["temple_length_mm"]; lh = dims["lens_height_mm"]
    wt = _estimate_weight(skey, mat_fam, rim_type, frame_size)
    inferred.append("physical_dimensions.weight_grams")
    wt_group = weight_group(wt)
    finish_type = finish_for(mat_fam)
    inferred.append("frame_attributes.finish_type")
    dims_notation = f"{lw}-{br}-{tl}"
    dims_display = f"{lw}□{br}-{tl}"
    fit = round(max(1.22, min(1.72, fw / 96.0)), 3)
    lift = 0.015
    pd_min, pd_max = _pd_fit(lw, br, tl, fw)
    rx_compat = _rx_compat(rim_type, lw, wt)
    pr = fi.SHAPE_PRIORS.get(skey, fi.SHAPE_PRIORS["square"])
    meas_ok = bool(geometry.get("ok")) and lens_source == "measured"
    if meas_ok:
        superellipse_n = geometry["superellipse_n"]
        upsweep_deg = geometry["upsweep_deg"]
    else:
        superellipse_n = pr[6]
        upsweep_deg = pr[7]
    aspect_ratio = (geometry.get("aspect_ratio") if geometry.get("ok") else None) or round(lw / lh, 3)
    rim_thickness_mm = geometry.get("rim_thickness_mm") if geometry.get("ok") else None
    if rim_thickness_mm is None:
        rim_thickness_mm = pr[8]
    contour = geometry.get("contour_embedding_vector") if geometry.get("ok") else None
    if not contour:
        contour = [1.0] * 16
    lens_alpha_ratio = geometry.get("lens_opening_alpha_ratio", 0.0) if geometry.get("ok") else 0.0
    lab_primary = fi.hex_to_lab(color_hex)
    lab_secondary = fi.hex_to_lab(temple_hex)
    de = fi.delta_e(lab_primary, lab_secondary)
    embedding = fi.proxy_embedding(skey, mat_fam, color_hex, temple_hex, past, aspect_ratio,
                                   superellipse_n, upsweep_deg, is_sun)
    tags = build_tags(skey, rim_type, mat_fam, past, transparent_frame, finish_type,
                      is_sun, gender, fw, wt, frame_color)
    aliases = _aliases(frame_color, skey, rim_type, mat_fam, is_sun, gender)
    hedge = _hedge_intervals(fw, wt, past, aspect_ratio, rim_thickness_mm)
    code = model_name or f"SKU {sku}"
    display = f"{frame_color} {rim_type} {shape_title}".replace("Full Rim Full Rim", "Full Rim")
    short_name = f"{frame_color.split()[0]} {rim_type} {shape_title}"
    frame_style = "Premium" if (price or 0) >= 2000 else "Standard"
    prescription_type = "Zero power (sunglasses)" if is_sun else "Single Vision / Zero Power"
    product_title = title
    if brand and brand.lower() not in product_title.lower():
        product_title = f"{product_title} {brand} {code}".strip()
    lens_regions_out = [{"cx": r["cx"], "cy": r["cy"], "rx": r["rx"], "ry": r["ry"]} for r in lens_regions_canvas]

    details = {
        "identity_and_links": {
            "sku_id": sku,
            "model_and_color_code": code,
            "brand_or_subbrand": brand,
            "product_title": product_title,
            "short_name": short_name,
            "collection": collection,
            "product_url": None,
            "category": classification_title(classification),
            "source": SOURCE_LABEL,
            "scraped_at": ts_iso,
        },
        "media_and_masks": {
            "front_facing_image_url": front_url or None,
            "alternate_angle_image_urls": [side_url] if side_url else [],
            "ar_or_3d_asset_url": None,
            "ar_3d_archive_url": None,
            "color_swatch_images": [front_url] if front_url else [],
            "derived_frame_cutout_png": cutout_rel,
            "derived_lens_mask_png": mask_rel,
            "local_assets": {"front": cutout_rel, "alt1": side_url or None, "alt2": None, "swatches": [], "glb": None},
            "render": {
                "engine": "procedural-fallback" if fallback_cutout else "photo-front-segmentation",
                "output_png": cutout_rel,
                "lens_mask_png": mask_rel,
                "lens_regions": lens_regions_out,
                "normalisation": norm_info,
            },
        },
        "physical_dimensions": {
            "frame_size_label": frame_size or None,
            "frame_width_mm": fw,
            "lens_width_mm": lw,
            "bridge_width_mm": br,
            "lens_height_mm": lh,
            "temple_length_mm": tl,
            "weight_grams": wt,
            "weight_group": wt_group,
            "frame_dimensions_notation": dims_notation,
        },
        "frame_attributes": {
            "shape": shape_title,
            "shape_slug": skey,
            "rim_type": rim_type,
            "material": frame_material or None,
            "frame_material": frame_material or None,
            "temple_material": temple_material or None,
            "material_family": mat_fam,
            "color_name": frame_color,
            "color_hex": color_hex,
            "color_hex_source": color_hex_source,
            "color_hex_name": color_hex_name,
            "color_hex_measured": color_hex_measured,
            "temple_color_name": frame_color,
            "temple_color_hex": temple_hex,
            "temple_color_hex_measured": temple_hex_measured,
            "temple_color_source": temple_color_source,
            "lens_color": lens_color,
            "lens_tint_alpha": lens_tint_alpha,
            "finish": "Premium" if frame_style == "Premium" else "Standard",
            "finish_type": finish_type,
            "gender_or_age_segment": gender,
            "style_tags_or_description": tags,
            "frame_style": frame_style,
            "prescription_type": prescription_type,
            "country_of_origin": None,
            "warranty": None,
        },
        "commerce_and_fulfillment": {
            "price_current": price,
            "price_mrp": mrp,
            "currency": "INR",
            "discount_pct": discount_pct,
            "discount_label": f"({discount_pct}% OFF)" if discount_pct else "",
            "in_stock": in_stock,
            "stock_count": stock_count,
            "stock_count_or_badge": stock_badge,
            "available_color_swatches_count": 1,
            "available_color_swatches": [{
                "product_id": sku,
                "model_name": model_name or code,
                "color_name": frame_color,
                "color_hex": color_hex,
                "color_code": None,
                "image_url": front_url or None,
                "price": {"price_mrp": mrp, "price_current": price, "currency": "INR", "discount_pct": discount_pct},
                "oos": not in_stock,
            }],
            "lens_compat_or_included_lens": {
                "included": classification,
                "single_vision": True,
                "bifocal_progressive": rim_type != "Rimless",
                "prescription_note": prescription_type,
            },
            "rating_and_review_count": {"rating": None, "rating_count": None, "review_count": None, "sample_reviews": []},
            "delivery_or_service_badges": ["Free delivery", "7-day return"],
        },
        "track_5_search_factors": {
            "visual_geometry_and_shape": {
                "frame_shape_category": skey,
                "superellipse_roundness_exponent": superellipse_n,
                "aspect_ratio_width_to_height": aspect_ratio,
                "corner_lift_or_upsweep": {
                    "degrees": upsweep_deg,
                    "glide_ratio": round(min(1.0, abs(upsweep_deg) / 25.0), 2),
                    "label": "pronounced upsweep" if upsweep_deg >= 12 else ("slight upsweep" if upsweep_deg >= 4 else "flat top"),
                },
                "rim_thickness_and_weight": {
                    "rim_thickness_mm": rim_thickness_mm,
                    "weight_grams": wt,
                    "weight_group": wt_group,
                },
                "rim_style": rim_type.lower(),
                "contour_embedding_vector": contour,
                "geometry_measured_from_render": meas_ok,
                "geometry_measured_from_image": meas_ok,
            },
            "optics_material_and_color": {
                "primary_and_secondary_color": {
                    "primary": {"name": frame_color, "hex": color_hex, "source": color_hex_source},
                    "secondary": {"name": frame_color, "hex": temple_hex, "source": temple_color_source},
                },
                "cielab_color_and_pastelness": {
                    "lab_primary": lab_primary,
                    "lab_secondary": lab_secondary,
                    "pastelness": past,
                    "pastel_label": pastel_label,
                    "delta_e_primary_to_secondary": de,
                },
                "transparency_and_alpha_ratio": {
                    "frame_material_alpha": frame_alpha,
                    "frame_is_transparent": transparent_frame,
                    "lens_tint_alpha": lens_tint_alpha,
                    "lens_opening_alpha_ratio": lens_alpha_ratio,
                },
                "finish_type": finish_type,
                "material_family": mat_fam,
                "siglip2_visual_embedding": embedding,
                "embedding_note": "24-d deterministic visual proxy (colour Lab, pastelness, shape one-hot, aspect, superellipse, upsweep, material); no vision-encoder weights in this pipeline",
            },
            "anthropometric_and_rx_fit": {
                "frame_width_mm": fw,
                "lens_width_mm": lw,
                "bridge_width_mm": br,
                "temple_length_mm": tl,
                "rx_power_and_index_compatibility": rx_compat,
                "pd_fit_range": {
                    "min_mm": pd_min,
                    "max_mm": pd_max,
                    "recommended_binocular_pd_mm": [pd_min, pd_max],
                    "inferred": True,
                },
            },
            "semantic_vibe_and_hedges": {
                "style_and_vibe_tags": tags,
                "relative_deltas": {},
                "hedge_intervals": hedge,
                "multilingual_query_aliases": aliases,
            },
            "track_4_fulfillment_and_inventory": {
                "in_stock_status": "in_stock" if in_stock else "out_of_stock",
                "hub_or_store_availability": {"total_atp": stock_count, "source": "sku_stock (synthetic practice stock)"},
                "lens_coating_and_lab_sla_availability": {
                    "included": classification,
                    "single_vision": True,
                    "bifocal_progressive": rim_type != "Rimless",
                },
                "price_and_budget_band": {
                    "price_current": price, "price_mrp": mrp, "currency": "INR",
                    "budget_band": ("under_1000" if (price or 0) < 1000 else
                                    "1000_2000" if (price or 0) < 2000 else
                                    "2000_3000" if (price or 0) < 3000 else "3000_plus"),
                },
                "backorder_or_request_eligibility": {"backorder": False, "request_only": not in_stock},
            },
        },
        "render_params": {
            "shape": skey,
            "superellipse_n": pr[6],
            "upsweep_deg": pr[7],
            "aspect_ratio": aspect_ratio,
            "lens_w_mm": lw,
            "lens_h_mm": lh,
            "bridge_mm": br,
            "temple_mm": tl,
            "frame_w_mm": fw,
            "rim_thickness_mm": rim_thickness_mm,
            "rim_type": rim_type,
            "material_family": mat_fam,
            "finish_type": finish_type,
            "primary_hex": color_hex,
            "secondary_hex": temple_hex,
            "lens_tint_hex": lens_hex_use,
            "lens_tint_alpha": lens_tint_alpha,
            "frame_alpha": frame_alpha,
            "transparent_frame": transparent_frame,
            "is_sunglasses": is_sun,
            "gender": gender,
            "measured_upsweep_deg": upsweep_deg,
        },
    }

    temple_obj = {
        "hex": temple_hex,
        "hexMeasured": temple_hex_measured,
        "alpha": frame_alpha,
        "metal": _temple_metal(temple_material, temple_hex, temple_pattern),
        "pattern": temple_pattern,
        "thicknessMm": round(max(2.0, min(7.0, 3.0 + (2.0 if mat_fam in ("acetate", "mixed_acetate_metal") else 0.0))), 1),
        "lengthMm": tl,
        "materialFamily": material_family(temple_material, temple_material) if temple_material else mat_fam,
        "colorName": frame_color,
        "colorSource": temple_color_source,
        "colorNote": temple_note,
    }
    inferred.append("frame_temples.thicknessMm")

    record = {
        "id": sku,
        "code": code,
        "name": title,
        "shape": skey,
        "color": frame_color,
        "image": cutout_rel,
        "fit": fit,
        "lift": lift,
        "lenses": lens_regions_out,
        "brand": brand,
        "collection": collection,
        "category": classification_title(classification),
        "material": frame_material or None,
        "materialFamily": mat_fam,
        "rimType": rim_type,
        "colorHex": color_hex,
        "templeHex": temple_hex,
        "templeColor": frame_color,
        "lensColor": lens_color,
        "lensTintAlpha": lens_tint_alpha,
        "gender": gender,
        "dimensions": dims_display,
        "dimensionsNotation": dims_notation,
        "frameWidthMm": fw,
        "lensWidthMm": lw,
        "lensHeightMm": lh,
        "bridgeMm": br,
        "templeMm": tl,
        "weightGrams": wt,
        "price": price,
        "mrp": mrp,
        "currency": "INR",
        "discountPct": discount_pct,
        "rating": None,
        "ratingCount": None,
        "reviewCount": None,
        "inStock": in_stock,
        "stockBadge": stock_badge,
        "includedLens": classification,
        "tags": tags,
        "swatchCount": 1,
        "productUrl": None,
        "source": "odin-practice-catalog",
        "imageSource": "procedural-fallback" if fallback_cutout else "lenskart-product-photo",
        "hinges": fi.find_hinges(canvas) if front_rgb is not None else [[0.05, 0.4], [0.95, 0.4]],
        "temple": temple_obj,
        "pastelness": past,
        "superellipseN": superellipse_n,
        "upsweepDeg": upsweep_deg,
        "geometry": {
            "contourEmbedding": contour,
            "aspectRatio": aspect_ratio,
            "rimThicknessMm": rim_thickness_mm,
            "lensOpeningAlphaRatio": lens_alpha_ratio,
            "pdFitMm": [pd_min, pd_max],
            "measuredFromRender": False,
            "measuredFromImage": meas_ok,
            "renderEngine": "procedural-fallback" if fallback_cutout else "photo-front-segmentation",
        },
        "inferredFields": sorted(set(inferred)),
        "details": details,
    }

    def size_of(p: Path | None) -> int | None:
        return p.stat().st_size if p and p.exists() else None

    return {
        "sku_id": sku,
        "record": record,
        "lenses": [
            {"position": "left" if i == 0 else "right", **r, "source": lens_source}
            for i, r in enumerate(sorted(lens_regions_out, key=lambda e: e["cx"]))
        ],
        "assets": {
            "front_image_url": front_url or None,
            "side_image_url": side_url or None,
            "cutout_png_path": cutout_rel,
            "lens_mask_png_path": mask_rel,
            "front_sha256": front_sha,
            "side_sha256": side_sha,
            "cutout_width_px": CUTOUT_WEBP_WIDTH,
            "cutout_height_px": round(fi.OUT_H * CUTOUT_WEBP_WIDTH / fi.OUT_W),
            "cutout_bytes": size_of(assets_dir / f"{sku}.webp"),
            "mask_bytes": size_of(assets_dir / f"{sku}-mask.png"),
        },
        "geometry": {
            "measured_from_image": meas_ok,
            "lens_detection": lens_mode if lens_source == "measured" else "prior",
            "view_angle": view_angle,
            "superellipse_n": geometry.get("superellipse_n") if geometry.get("ok") else None,
            "superellipse_fit_error": geometry.get("superellipse_fit_error") if geometry.get("ok") else None,
            "aspect_ratio": geometry.get("aspect_ratio") if geometry.get("ok") else None,
            "upsweep_deg": geometry.get("upsweep_deg") if geometry.get("ok") else None,
            "rim_thickness_mm": geometry.get("rim_thickness_mm") if geometry.get("ok") else None,
            "lens_pixels": geometry.get("lens_pixels") if geometry.get("ok") else None,
            "lens_opening_alpha_ratio": lens_alpha_ratio,
            "contour_embedding": contour,
            "lens_bbox_left": (geometry.get("lens_bbox") or {}).get("left") if geometry.get("ok") else None,
            "lens_bbox_right": (geometry.get("lens_bbox") or {}).get("right") if geometry.get("ok") else None,
            "source_width_px": norm_info.get("source_width_px") or 0,
            "source_height_px": norm_info.get("source_height_px") or 0,
            "normalisation_scale": norm_info.get("normalisation_scale"),
            "source_bbox": norm_info.get("source_bbox"),
            "px_per_mm": geometry.get("px_per_mm") if geometry.get("ok") else None,
            "frame_alpha_measured": frame_alpha_measured,
        },
        "factors": {
            "shape_category": skey,
            "pastel_label": pastel_label,
            "lab_primary": lab_primary,
            "lab_secondary": lab_secondary,
            "delta_e": de,
            "finish_type": finish_type,
            "frame_alpha": frame_alpha,
            "transparent_frame": transparent_frame,
            "style_tags": tags,
            "multilingual_aliases": aliases,
            "hedge_intervals": hedge,
            "relative_deltas": {},
            "rx_compat": rx_compat,
            "pd_fit_min_mm": pd_min,
            "pd_fit_max_mm": pd_max,
            "embedding": embedding,
            "embedding_source": "proxy",
        },
        "temple": {
            "color_name": frame_color,
            "color_hex": temple_hex,
            "color_source": temple_color_source,
            "has_metal": temple_obj["metal"],
            "pattern": temple_pattern,
            "thickness": "thick" if temple_obj["thicknessMm"] >= 4.2 else "medium",
            "temple": temple_obj,
        },
        "summary": {
            "lens_source": lens_source, "lens_mode": lens_mode, "view_angle": view_angle,
            "meas_ok": meas_ok, "color_hex": color_hex, "temple_hex": temple_hex,
            "frame_width_mm": fw, "weight_grams": wt, "pastelness": past,
        },
    }


# ---------------------------------------------------------------------------
# relative deltas (across the whole catalogue, after pass 1)
# ---------------------------------------------------------------------------
def apply_relative_deltas(results: list[dict]) -> None:
    if not results:
        return
    fw_med = statistics.median(r["summary"]["frame_width_mm"] for r in results)
    wt_med = statistics.median(r["summary"]["weight_grams"] for r in results)
    past_med = statistics.median(r["summary"]["pastelness"] for r in results)
    prices = [r["record"]["price"] for r in results if r["record"]["price"]]
    price_med = statistics.median(prices) if prices else 0
    for r in results:
        rec = r["record"]
        rd = {
            "frame_width_mm": {"catalogue_median": fw_med, "delta": round(rec["frameWidthMm"] - fw_med, 1),
                               "delta_pct": round((rec["frameWidthMm"] - fw_med) / max(1, fw_med) * 100, 1)},
            "weight_grams": {"catalogue_median": wt_med, "delta": round(rec["weightGrams"] - wt_med, 1),
                             "delta_pct": round((rec["weightGrams"] - wt_med) / max(1, wt_med) * 100, 1)},
            "pastelness": {"catalogue_median": past_med, "delta": round(rec["pastelness"] - past_med, 3)},
            "price": {"catalogue_median": price_med, "delta": (rec["price"] - price_med) if rec["price"] else None,
                      "delta_pct": round((rec["price"] - price_med) / max(1, price_med) * 100, 1) if rec["price"] else None},
            "basis": f"median across all {len(results)} catalog frames",
        }
        rec["details"]["track_5_search_factors"]["semantic_vibe_and_hedges"]["relative_deltas"] = rd
        r["factors"]["relative_deltas"] = rd


# ---------------------------------------------------------------------------
# DB upsert
# ---------------------------------------------------------------------------
UPSERTS = {
    "catalog": """
        update catalog set image_url = coalesce(nullif(image_url, ''), %s),
               side_image_url = %s, frame_processed_at = now()
        where sku_id = %s
    """,
    "frame_profiles": """
        insert into frame_profiles (
            sku_id, code, name, shape, color, image, fit, lift, brand, collection, category, material,
            material_family, rim_type, color_hex, color_hex_name, color_hex_measured, temple_color,
            temple_hex, lens_color, lens_tint_alpha, gender, dimensions, dimensions_notation,
            frame_width_mm, lens_width_mm, lens_height_mm, bridge_mm, temple_mm, weight_grams,
            frame_size, price, mrp, currency, discount_pct, rating, rating_count, review_count,
            in_stock, stock_badge, stock_count, included_lens, swatch_count, product_url,
            pastelness, superellipse_n, upsweep_deg, source, image_source, data_quality,
            inferred_fields, record, updated_at)
        values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
        on conflict (sku_id) do update set
            code = excluded.code, name = excluded.name, shape = excluded.shape, color = excluded.color,
            image = excluded.image, fit = excluded.fit, lift = excluded.lift, brand = excluded.brand,
            collection = excluded.collection, category = excluded.category, material = excluded.material,
            material_family = excluded.material_family, rim_type = excluded.rim_type,
            color_hex = excluded.color_hex, color_hex_name = excluded.color_hex_name,
            color_hex_measured = excluded.color_hex_measured, temple_color = excluded.temple_color,
            temple_hex = excluded.temple_hex, lens_color = excluded.lens_color,
            lens_tint_alpha = excluded.lens_tint_alpha, gender = excluded.gender,
            dimensions = excluded.dimensions, dimensions_notation = excluded.dimensions_notation,
            frame_width_mm = excluded.frame_width_mm, lens_width_mm = excluded.lens_width_mm,
            lens_height_mm = excluded.lens_height_mm, bridge_mm = excluded.bridge_mm,
            temple_mm = excluded.temple_mm, weight_grams = excluded.weight_grams,
            frame_size = excluded.frame_size, price = excluded.price, mrp = excluded.mrp,
            currency = excluded.currency, discount_pct = excluded.discount_pct,
            rating = excluded.rating, rating_count = excluded.rating_count,
            review_count = excluded.review_count, in_stock = excluded.in_stock,
            stock_badge = excluded.stock_badge, stock_count = excluded.stock_count,
            included_lens = excluded.included_lens, swatch_count = excluded.swatch_count,
            product_url = excluded.product_url, pastelness = excluded.pastelness,
            superellipse_n = excluded.superellipse_n, upsweep_deg = excluded.upsweep_deg,
            source = excluded.source, image_source = excluded.image_source,
            data_quality = excluded.data_quality, inferred_fields = excluded.inferred_fields,
            record = excluded.record, updated_at = now()
    """,
    "frame_lenses": """
        insert into frame_lenses (sku_id, position, cx, cy, rx, ry, source)
        values (%s,%s,%s,%s,%s,%s,%s)
        on conflict (sku_id, position) do update set
            cx = excluded.cx, cy = excluded.cy, rx = excluded.rx, ry = excluded.ry, source = excluded.source
    """,
    "frame_assets": """
        insert into frame_assets (sku_id, front_image_url, side_image_url, cutout_png_path, lens_mask_png_path,
            front_sha256, side_sha256, cutout_width_px, cutout_height_px, cutout_bytes, mask_bytes, extracted_at)
        values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
        on conflict (sku_id) do update set
            front_image_url = excluded.front_image_url, side_image_url = excluded.side_image_url,
            cutout_png_path = excluded.cutout_png_path, lens_mask_png_path = excluded.lens_mask_png_path,
            front_sha256 = excluded.front_sha256, side_sha256 = excluded.side_sha256,
            cutout_width_px = excluded.cutout_width_px, cutout_height_px = excluded.cutout_height_px,
            cutout_bytes = excluded.cutout_bytes, mask_bytes = excluded.mask_bytes, extracted_at = now()
    """,
    "frame_geometry": """
        insert into frame_geometry (sku_id, measured_from_image, lens_detection, view_angle,
            superellipse_n, superellipse_fit_error, aspect_ratio, upsweep_deg, rim_thickness_mm,
            lens_pixels, lens_opening_alpha_ratio, contour_embedding, lens_bbox_left, lens_bbox_right,
            source_width_px, source_height_px, normalisation_scale, source_bbox, px_per_mm,
            frame_alpha_measured, updated_at)
        values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
        on conflict (sku_id) do update set
            measured_from_image = excluded.measured_from_image, lens_detection = excluded.lens_detection,
            view_angle = excluded.view_angle, superellipse_n = excluded.superellipse_n,
            superellipse_fit_error = excluded.superellipse_fit_error, aspect_ratio = excluded.aspect_ratio,
            upsweep_deg = excluded.upsweep_deg, rim_thickness_mm = excluded.rim_thickness_mm,
            lens_pixels = excluded.lens_pixels, lens_opening_alpha_ratio = excluded.lens_opening_alpha_ratio,
            contour_embedding = excluded.contour_embedding, lens_bbox_left = excluded.lens_bbox_left,
            lens_bbox_right = excluded.lens_bbox_right, source_width_px = excluded.source_width_px,
            source_height_px = excluded.source_height_px, normalisation_scale = excluded.normalisation_scale,
            source_bbox = excluded.source_bbox, px_per_mm = excluded.px_per_mm,
            frame_alpha_measured = excluded.frame_alpha_measured, updated_at = now()
    """,
    "frame_search_factors": """
        insert into frame_search_factors (sku_id, shape_category, pastel_label, lab_primary, lab_secondary,
            delta_e, finish_type, frame_alpha, transparent_frame, style_tags, multilingual_aliases,
            hedge_intervals, relative_deltas, rx_compat, pd_fit_min_mm, pd_fit_max_mm, embedding,
            embedding_source, updated_at)
        values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
        on conflict (sku_id) do update set
            shape_category = excluded.shape_category, pastel_label = excluded.pastel_label,
            lab_primary = excluded.lab_primary, lab_secondary = excluded.lab_secondary,
            delta_e = excluded.delta_e, finish_type = excluded.finish_type,
            frame_alpha = excluded.frame_alpha, transparent_frame = excluded.transparent_frame,
            style_tags = excluded.style_tags, multilingual_aliases = excluded.multilingual_aliases,
            hedge_intervals = excluded.hedge_intervals, relative_deltas = excluded.relative_deltas,
            rx_compat = excluded.rx_compat, pd_fit_min_mm = excluded.pd_fit_min_mm,
            pd_fit_max_mm = excluded.pd_fit_max_mm, embedding = excluded.embedding,
            embedding_source = excluded.embedding_source, updated_at = now()
    """,
    "frame_temples": """
        insert into frame_temples (sku_id, color_name, color_hex, color_source, has_metal, pattern, thickness, temple)
        values (%s,%s,%s,%s,%s,%s,%s,%s)
        on conflict (sku_id) do update set
            color_name = excluded.color_name, color_hex = excluded.color_hex,
            color_source = excluded.color_source, has_metal = excluded.has_metal,
            pattern = excluded.pattern, thickness = excluded.thickness, temple = excluded.temple
    """,
}


def upsert_all(conn: psycopg.Connection, results: list[dict]) -> None:
    cat_rows, prof_rows, lens_rows, asset_rows, geo_rows, fac_rows, tmp_rows = [], [], [], [], [], [], []
    for r in results:
        rec = r["record"]
        cat_rows.append((r["assets"]["front_image_url"], r["assets"]["side_image_url"], r["sku_id"]))
        prof_rows.append((
            r["sku_id"], rec["code"], rec["name"], rec["shape"], rec["color"], rec["image"],
            rec["fit"], rec["lift"], rec["brand"], rec["collection"], rec["category"], rec["material"],
            rec["materialFamily"], rec["rimType"], rec["colorHex"],
            rec["details"]["frame_attributes"]["color_hex_name"],
            rec["details"]["frame_attributes"]["color_hex_measured"], rec["templeColor"],
            rec["templeHex"], rec["lensColor"], rec["lensTintAlpha"], rec["gender"],
            rec["dimensions"], rec["dimensionsNotation"], rec["frameWidthMm"], rec["lensWidthMm"],
            rec["lensHeightMm"], rec["bridgeMm"], rec["templeMm"], rec["weightGrams"],
            rec["details"]["physical_dimensions"]["frame_size_label"],
            rec["price"], rec["mrp"], rec["currency"], rec["discountPct"], rec["rating"],
            rec["ratingCount"], rec["reviewCount"], rec["inStock"], rec["stockBadge"],
            rec["details"]["commerce_and_fulfillment"]["stock_count"], rec["includedLens"],
            rec["swatchCount"], rec["productUrl"], rec["pastelness"], rec["superellipseN"],
            rec["upsweepDeg"], rec["source"], rec["imageSource"],
            "measured" if r["geometry"]["measured_from_image"] else "prior-geometry",
            rec["inferredFields"], Jsonb(rec)))
        for l in r["lenses"]:
            lens_rows.append((r["sku_id"], l["position"], l["cx"], l["cy"], l["rx"], l["ry"], l["source"]))
        a = r["assets"]
        asset_rows.append((
            r["sku_id"], a["front_image_url"], a["side_image_url"], a["cutout_png_path"],
            a["lens_mask_png_path"], a["front_sha256"], a["side_sha256"], a["cutout_width_px"],
            a["cutout_height_px"], a["cutout_bytes"], a["mask_bytes"]))
        g = r["geometry"]
        geo_rows.append((
            r["sku_id"], g["measured_from_image"], g["lens_detection"], g["view_angle"],
            g["superellipse_n"], g["superellipse_fit_error"], g["aspect_ratio"], g["upsweep_deg"],
            g["rim_thickness_mm"], g["lens_pixels"], g["lens_opening_alpha_ratio"],
            g["contour_embedding"], g["lens_bbox_left"], g["lens_bbox_right"],
            g["source_width_px"], g["source_height_px"], g["normalisation_scale"],
            g["source_bbox"], g["px_per_mm"], g["frame_alpha_measured"]))
        f = r["factors"]
        fac_rows.append((
            r["sku_id"], f["shape_category"], f["pastel_label"], f["lab_primary"], f["lab_secondary"],
            f["delta_e"], f["finish_type"], f["frame_alpha"], f["transparent_frame"], f["style_tags"],
            Jsonb(f["multilingual_aliases"]), Jsonb(f["hedge_intervals"]), Jsonb(f["relative_deltas"]),
            Jsonb(f["rx_compat"]), f["pd_fit_min_mm"], f["pd_fit_max_mm"], f["embedding"],
            f["embedding_source"]))
        t = r["temple"]
        tmp_rows.append((
            r["sku_id"], t["color_name"], t["color_hex"], t["color_source"], t["has_metal"],
            t["pattern"], t["thickness"], Jsonb(t["temple"])))
    with conn.cursor() as cur:
        cur.executemany(UPSERTS["catalog"], cat_rows)
        cur.executemany(UPSERTS["frame_profiles"], prof_rows)
        cur.executemany(UPSERTS["frame_lenses"], lens_rows)
        cur.executemany(UPSERTS["frame_assets"], asset_rows)
        cur.executemany(UPSERTS["frame_geometry"], geo_rows)
        cur.executemany(UPSERTS["frame_search_factors"], fac_rows)
        cur.executemany(UPSERTS["frame_temples"], tmp_rows)
    conn.commit()


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def load_products(conn: psycopg.Connection, only: list[str] | None, limit: int | None) -> list[dict]:
    sql = """
        select c.sku_id, c.title, c.brand, c.frame_shape, c.frame_type, c.frame_material,
               c.frame_color, c.frame_size, c.product_gender, c.classification, c.model_name,
               c.price_paise, c.market_price_paise, c.rating, c.image_url, c.raw,
               coalesce(s.atp, 0) as stock_count
        from catalog c
        left join (select sku_id, sum(atp_qty) as atp from sku_stock group by sku_id) s
          on s.sku_id = c.sku_id
    """
    params: list = []
    if only:
        sql += " where c.sku_id = any(%s)"
        params.append(only)
    sql += " order by c.sku_id"
    if limit:
        sql += " limit %s"
        params.append(limit)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return list(cur.fetchall())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--only", action="append", default=None)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--no-db", action="store_true", help="do not write to Supabase")
    ap.add_argument("--catalog-out", default=None, help="write the merged try-on catalog JSON here")
    ap.add_argument("--assets-dir", default=str(ROOT / ASSETS_REL))
    args = ap.parse_args()

    load_env_file(ROOT / ".env")
    dsn = database_url()
    assets_dir = Path(args.assets_dir)
    assets_dir.mkdir(parents=True, exist_ok=True)
    ts_iso = _to_iso(time.time())

    with psycopg.connect(dsn, connect_timeout=20, prepare_threshold=None) as conn:
        products = load_products(conn, args.only, args.limit)
        print(f"processing {len(products)} catalog frames", flush=True)
        results: list[dict] = []
        failures: list[tuple[str, str]] = []
        with httpx.Client(follow_redirects=True, limits=httpx.Limits(max_connections=16)) as client:
            def work(p):
                try:
                    return extract_one(p, assets_dir, client, ts_iso)
                except Exception as e:  # keep going, report at the end
                    import traceback
                    traceback.print_exc()
                    return {"_error": f"{type(e).__name__}: {e}", "sku_id": p["sku_id"]}

            t0 = time.time()
            with cf.ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
                futs = {ex.submit(work, p): p["sku_id"] for p in products}
                done = 0
                for fut in cf.as_completed(futs):
                    res = fut.result()
                    done += 1
                    if "_error" in res:
                        failures.append((res["sku_id"], res["_error"]))
                    else:
                        results.append(res)
                    if done % 25 == 0 or done == len(products):
                        el = time.time() - t0
                        measured = sum(1 for r in results if r["geometry"]["measured_from_image"])
                        print(f"  [{done}/{len(products)}] {el:.0f}s  measured={measured}  failures={len(failures)}",
                              flush=True)
        results.sort(key=lambda r: r["sku_id"])
        apply_relative_deltas(results)
        if args.catalog_out:
            from collections import Counter

            def counts(key: str) -> dict[str, int]:
                return dict(sorted(Counter(str(r["record"].get(key) or "unknown") for r in results).items()))

            frames = [r["record"] for r in results]
            payload = {
                "note": ("Lenskart frame catalog built from the 757-SKU Supabase catalog; "
                         "cutouts, lens geometry, hinges and temple data are measured from "
                         "the product photos or derived from catalog attributes."),
                "source": SOURCE_LABEL,
                "generated_at": _to_iso(time.time()),
                "summary": {
                    "total": len(frames),
                    "by_shape": counts("shape"),
                    "by_material_family": counts("materialFamily"),
                    "by_rim_type": counts("rimType"),
                    "by_category": counts("category"),
                },
                "frames": frames,
            }
            out_path = Path(args.catalog_out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            print(f"wrote {len(frames)} frames to {out_path} ({out_path.stat().st_size} bytes)", flush=True)
        if not args.no_db:
            upsert_all(conn, results)
            print(f"upserted {len(results)} frames into Supabase", flush=True)
        # summary by lens source / view
        from collections import Counter
        src = Counter(r["summary"]["lens_source"] for r in results)
        view = Counter(r["geometry"]["view_angle"] for r in results)
        print("lens source:", dict(src), "view:", dict(view), "failures:", failures[:10])
        print("done", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
