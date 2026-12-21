#!/usr/bin/env python3
"""Convert frame cutouts to 900px WebP and point catalog.json at them.

The mirror loads ten cutouts on every session; 1200px PNGs average ~166 KB each.
WebP at 900px averages ~30 KB and keeps the same 2:1 layout the lens geometry expects.

Usage:
  python db/optimize_frame_assets.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.build_frame_catalog import CUTOUT_WEBP_WIDTH, save_cutout  # noqa: E402

ASSETS = ROOT / "frontend/public/frames"


def _rewrite(value, old: str, new: str):
    if isinstance(value, str):
        return new if value == old else value
    if isinstance(value, list):
        return [_rewrite(v, old, new) for v in value]
    if isinstance(value, dict):
        return {k: _rewrite(v, old, new) for k, v in value.items()}
    return value


def main() -> None:
    cat_path = ASSETS / "catalog.json"
    cat = json.loads(cat_path.read_text())
    converted = 0
    for i, frame in enumerate(cat["frames"]):
        sku = frame["id"]
        png = ASSETS / f"{sku}.png"
        webp = ASSETS / f"{sku}.webp"
        if png.exists():
            save_cutout(Image.open(png).convert("RGBA"), webp)
            converted += 1
        if not webp.exists():
            continue
        with Image.open(webp) as check:
            check.load()
        rel = f"/frames/{sku}.webp"
        frame["image"] = rel
        assets = frame.get("assets")
        if isinstance(assets, dict):
            if assets.get("cutout_png_path"):
                assets["cutout_png_path"] = rel
            assets["cutout_width_px"] = check.width
            assets["cutout_height_px"] = check.height
            assets["cutout_bytes"] = webp.stat().st_size
        cat["frames"][i] = _rewrite(frame, f"/frames/{sku}.png", rel)
        if png.exists():
            png.unlink()
    cat_path.write_text(json.dumps(cat, ensure_ascii=False, separators=(",", ":")))
    print(f"converted {converted} cutouts to WebP")


if __name__ == "__main__":
    main()
