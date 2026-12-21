#!/usr/bin/env python3
"""Replace angled / 3-quarter product-photo cutouts with clean symmetric front renders.

Lenskart's front product photo is a 3/4 shot with unfolded temple arms for some
SKUs. Those cutouts render skewed on the face with the arms baked in, so they
are rebuilt here as front-facing renders from the frame's own dimensions,
shape, rim type and colour. Front-on product cutouts are left untouched.

Usage:
  python db/rectify_angled_frames.py
  python db/rectify_angled_frames.py --dry-run
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db import frame_image as fi  # noqa: E402
from db.build_frame_catalog import render_fallback_cutout, save_cutout  # noqa: E402

ASSETS = ROOT / "frontend/public/frames"
SKEW_LIMIT = 0.06
SPAN_TARGET = 0.82


def lens_skew(frame: dict) -> float:
    lenses = frame.get("lenses") or []
    if len(lenses) < 2:
        return 9.0
    a, b = sorted(lenses, key=lambda e: e["cx"])[:2]
    return max(
        abs(a["rx"] - b["rx"]) / max(a["rx"], b["rx"]),
        abs(a["ry"] - b["ry"]) / max(a["ry"], b["ry"]),
        abs(a["cy"] - b["cy"]) / max(a["ry"], b["ry"]),
    )


def front_lenses(frame: dict) -> list[dict]:
    fw = float(frame.get("frameWidthMm") or 139)
    lw = float(frame.get("lensWidthMm") or 52)
    lh = float(frame.get("lensHeightMm") or 39)
    br = float(frame.get("bridgeMm") or 19)
    raw_span = (2 * lw + br) / fw
    k = min(1.05, SPAN_TARGET / raw_span)
    rx = 0.5 * k * lw / fw
    ry = 2 * rx * (lh / lw)
    cx_off = 0.5 * k * (lw + br) / fw
    return [
        {"cx": round(0.5 - cx_off, 4), "cy": 0.5, "rx": round(rx, 4), "ry": round(ry, 4)},
        {"cx": round(0.5 + cx_off, 4), "cy": 0.5, "rx": round(rx, 4), "ry": round(ry, 4)},
    ]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    cat_path = ASSETS / "catalog.json"
    cat = json.loads(cat_path.read_text())
    fixed = []
    for frame in cat["frames"]:
        if frame.get("imageSource") == "procedural-fallback":
            continue
        if lens_skew(frame) < SKEW_LIMIT:
            continue
        sku = frame["id"]
        lenses = front_lenses(frame)
        skew = lens_skew(frame)
        fixed.append((sku, round(skew, 2)))
        if args.dry_run:
            continue
        skey = fi.shape_key(frame.get("shape") or "", frame.get("name") or "")
        rim = frame.get("rimType") or "Full Rim"
        color = frame.get("colorHex") or "#222222"
        canvas = render_fallback_cutout(lenses, skey, rim, color)
        save_cutout(canvas, ASSETS / f"{sku}.webp")
        fi.lens_mask_image(lenses).save(ASSETS / f"{sku}-mask.png", optimize=True)

        frame["lenses"] = lenses
        l, r = lenses
        frame["hinges"] = [
            [round(l["cx"] - l["rx"] - 0.056, 4), round(l["cy"] - l["ry"] * 0.70, 4)],
            [round(r["cx"] + r["rx"] + 0.057, 4), round(r["cy"] - r["ry"] * 0.70, 4)],
        ]
        frame["imageSource"] = "procedural-front-render"
        geom = frame.setdefault("geometry", {})
        geom["renderEngine"] = "procedural-front-render"
        geom["measuredFromImage"] = False
        geom["aspectRatio"] = round(float(frame.get("lensWidthMm") or 52) / float(frame.get("lensHeightMm") or 39), 3)
        rec = frame.setdefault("record", {})
        vg = rec.setdefault("visual_geometry_and_shape", {})
        if isinstance(vg, dict):
            vg["render_engine"] = "procedural-front-render"
        det = frame.setdefault("details", {})
        render = det.setdefault("media_and_masks", {}).setdefault("render", {})
        render["engine"] = "procedural-front-render"
        render["lens_regions"] = lenses
        render["source_view"] = "angled-product-photo"
    if not args.dry_run:
        cat_path.write_text(json.dumps(cat, ensure_ascii=False, separators=(",", ":")))
    print(f"replaced {len(fixed)} angled cutouts with front renders")
    for sku, skew in fixed[:10]:
        print(f"  {sku} skew={skew}")


if __name__ == "__main__":
    main()
