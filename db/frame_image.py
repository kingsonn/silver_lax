"""Image parsing for the 757-frame Lenskart catalogue (front + side product photos).

Turns a white-background Lenskart product photo into the same artefacts and
measurements the 59-frame catalogue uses:
  - 1200x600 RGBA cutout (frame spans 1120 px, lens openings transparent)
  - 1200x600 lens-mask PNG (opaque white inside the two lens ellipses)
  - lens-opening ellipses in canvas fractions
  - superellipse n, aspect ratio, upsweep, rim thickness, contour embedding
  - frame colour (sampled from the cutout), temple colour (sampled from the side photo)
"""
from __future__ import annotations

import colorsys
import math
import re
import statistics

import cv2
import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage as ndi

OUT_W, OUT_H = 1200, 600
FRAME_WIDTH_PX = 1120.0

# shape priors (from the 59-frame catalogue, render_frames.py / scrape_lenskart.py)
SHAPE_PRIORS = {
    # lens_w, lens_h, bridge, temple, frame_w, weight, superellipse n, upsweep deg, rim thickness mm
    "round": (49, 45, 20, 145, 134, 16, 2.0, 4, 2.6),
    "oval": (52, 38, 19, 145, 140, 15, 2.0, 2, 2.2),
    "square": (52, 45, 19, 145, 141, 19, 4.2, 2, 3.0),
    "rectangle": (54, 38, 18, 145, 143, 18, 4.8, 1, 2.8),
    "cat-eye": (52, 42, 18, 143, 140, 17, 3.1, 16, 2.8),
    "aviator": (56, 46, 17, 142, 144, 20, 3.0, 5, 1.9),
    "geometric": (50, 43, 19, 144, 139, 17, 3.6, 8, 2.5),
    "clubmaster": (51, 43, 20, 146, 140, 20, 3.8, 4, 2.6),
}

# lens-ellipse priors in canvas fractions (medians of the 59 measured frames per shape)
LENS_PRIORS = {
    "round": (0.2353, 0.1628, 0.2846, 0.5),
    "square": (0.2291, 0.1658, 0.2633, 0.5),
    "rectangle": (0.229, 0.1701, 0.2368, 0.5),
    "oval": (0.2315, 0.1651, 0.2296, 0.5),
    "cat-eye": (0.2569, 0.167, 0.2429, 0.5),
    "aviator": (0.2314, 0.1721, 0.2952, 0.5),
    "geometric": (0.2366, 0.1707, 0.2836, 0.5),
    "clubmaster": (0.2291, 0.1658, 0.2633, 0.5),
}

FRAME_SIZE_WIDTH_MM = {
    "extra narrow": 126, "narrow": 132, "medium": 139, "wide": 146, "extra wide": 152,
}

FRAME_SIZE_TEMPLE_MM = {
    "extra narrow": 140, "narrow": 143, "medium": 145, "wide": 147, "extra wide": 148,
}

# colour name -> (hex, pattern) tones (build_temple_data.py NAME_HEX)
NAME_HEX = [
    (r"rose gold", "#c68f7d", None),
    (r"matte gold", "#b8934a", "metal"),
    (r"shiny gold|golden|gold", "#c9a24b", "metal"),
    (r"silver", "#b9bcc1", "metal"),
    (r"matte dark gun", "#3f4248", "metal"),
    (r"shiny gunmetal|light gunmetal", "#63676f", "metal"),
    (r"dark gunmetal|dark gun", "#45484f", "metal"),
    (r"gunmetal", "#555961", "metal"),
    (r"tortoise|tort", "#6b4128", "tortoise"),
    (r"demi", "#5a3324", "tortoise"),
    (r"transparent olive green", "#9aa57d", "clear"),
    (r"olive green", "#6f7a52", None),
    (r"green transparent", "#8fb58f", "clear"),
    (r"pink transparent", "#e8a7b5", "clear"),
    (r"purple transparent", "#b39ad4", "clear"),
    (r"red transparent", "#d97076", "clear"),
    (r"yellow transparent", "#e9d98a", "clear"),
    (r"grey transparent|gray transparent", "#aab0b6", "clear"),
    (r"crystal transparent|crystal", "#dfe2e5", "clear"),
    (r"transparent", "#e2e4e7", "clear"),
    (r"turquoise", "#57a9a6", None),
    (r"sky blue", "#8cb4dc", None),
    (r"blue", "#4f74a8", None),
    (r"purple", "#8d6bb8", None),
    (r"pink", "#e08fa1", None),
    (r"red", "#a83a3f", None),
    (r"orange", "#cf8540", None),
    (r"yellow", "#d8c05a", None),
    (r"golden brown", "#8a6a3e", None),
    (r"dark brown", "#4a3428", None),
    (r"brown", "#5a3d2c", None),
    (r"light grey", "#b9b9bc", None),
    (r"grey|gray", "#7f8186", None),
    (r"black", "#1f1f22", None),
]

LENS_COLOR_HEX = {
    "grey": "#3a3f44", "green": "#33523f", "brown": "#5a3c28", "blue": "#2f4863",
    "black": "#1d1d20", "gold": "#8a6a2c", "mirror": "#9aa7b3",
}


def shape_key(raw_shape: str, hint: str = "") -> str:
    s = (raw_shape or "").lower()
    for k in ("cat eye", "cat-eye", "cateye"):
        if k in s:
            return "cat-eye"
    for k in ("round", "oval", "square", "rectangle", "aviator", "geometric", "clubmaster", "wayfarer", "butterfly", "hexagon"):
        if k in s:
            return {"wayfarer": "square", "hexagon": "geometric", "butterfly": "cat-eye"}.get(k, k)
    desc = (hint or "").lower()
    for k in ("round", "oval", "square", "rectangle", "aviator", "geometric", "cat-eye", "clubmaster"):
        if k in desc:
            return k
    return "square"


def tone_for(color_name: str) -> tuple[str, str | None]:
    for pat, hx, pattern in NAME_HEX:
        if re.search(pat, color_name or "", re.I):
            return hx, pattern
    return "#3b3b40", None


def hex_to_rgb(hexv: str) -> tuple[float, float, float]:
    h = hexv.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def rgb_to_hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(int(round(max(0, min(255, float(v))))) for v in rgb[:3])


def to_hls(hexv: str) -> tuple[float, float, float]:
    r, g, b = hex_to_rgb(hexv)
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    return h * 360, l, s


def hex_to_lab(hex_color: str) -> list[float]:
    """CIELAB (D65) from an sRGB hex string (same formula as the 59-frame builder)."""
    r, g, b = hex_to_rgb(hex_color or "#808080")

    def lin(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = lin(r), lin(g), lin(b)
    x = (r * 0.4124 + g * 0.3576 + b * 0.1805) / 0.95047
    y = r * 0.2126 + g * 0.7152 + b * 0.0722
    z = (r * 0.0193 + g * 0.1192 + b * 0.9505) / 1.08883

    def f(t):
        return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116

    fx, fy, fz = f(x), f(y), f(z)
    return [round(116 * fy - 16, 2), round(500 * (fx - fy), 2), round(200 * (fy - fz), 2)]


def pastelness_of(hexv: str, label_hint: str = "") -> tuple[float, str]:
    _, l, s = to_hls(hexv)
    past = round(max(0.0, min(1.0, 0.6 * l + 0.4 * s)), 3)
    lab = hex_to_lab(hexv)
    if past >= 0.72:
        label = "light pastel"
    elif past >= 0.58:
        label = "soft pastel"
    elif past >= 0.42:
        label = f"{'warm' if lab[2] > 0 else 'cool'} mid-tone"
    else:
        label = "deep tone"
    if re.search(r"transparent|crystal|clear", label_hint or "", re.I) and past >= 0.45:
        label = "sheer pastel" if past >= 0.62 else label
    return past, label


def delta_e(lab1: list[float], lab2: list[float]) -> float:
    return round(math.sqrt(sum((a - b) ** 2 for a, b in zip(lab1, lab2))), 2)


def agrees(sample: str, expected: str) -> bool:
    sh, sl, ss = to_hls(sample)
    eh, el, es = to_hls(expected)
    chromatic = es > 0.22 and el < 0.86
    if chromatic:
        if ss < 0.28:
            return False
        dh = abs((sh - eh + 180) % 360 - 180)
        return dh <= 20 and abs(sl - el) <= 0.09
    return ss < 0.15 and abs(sl - el) <= 0.16


# ---------------------------------------------------------------------------
# segmentation: product photo on white -> cutout RGBA + lens ellipses
# ---------------------------------------------------------------------------
def _clean_components(mask: np.ndarray, min_area: int = 120) -> np.ndarray:
    lab, n = ndi.label(mask, structure=np.ones((3, 3), int))
    if n == 0:
        return mask
    objs = ndi.find_objects(lab)
    areas = ndi.sum(mask, lab, index=np.arange(1, n + 1))
    h, w = mask.shape
    out = np.zeros_like(mask)
    for i in range(1, n + 1):
        a = areas[i - 1]
        if a < min_area:
            continue
        sl = objs[i - 1]
        cy = (sl[0].start + sl[0].stop) / 2
        cx = (sl[1].start + sl[1].stop) / 2
        # watermark / "Air Light Weight" logo text: small, disconnected, bottom-right
        if a < 4500 and cy > 0.84 * h and cx > 0.56 * w:
            continue
        out |= lab == i
    return out


def _alpha_from_rgb(rgb: np.ndarray) -> np.ndarray:
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    mn = rgb.min(2)
    chroma = rgb.max(2) - mn
    dist = np.sqrt(((255 - r) ** 2 + (255 - g) ** 2 + (255 - b) ** 2) / 3.0)
    score = dist + 0.9 * chroma
    a = np.clip((score - 17.0) / (38.0 - 17.0), 0, 1)
    # soft neutral shadows under the frame fade to a ghost instead of solid white
    shadow = (chroma < 5) & (mn > 212)
    return np.where(shadow, a * 0.2, a)


def _hull(m: np.ndarray) -> np.ndarray:
    ys, xs = np.nonzero(m)
    pts = np.stack([xs, ys], axis=1).astype(np.int32)
    hull = cv2.convexHull(pts)
    h, w = m.shape
    hm = np.zeros((h, w), np.uint8)
    cv2.fillConvexPoly(hm, hull, 1)
    return hm > 0


def _bbox_of_mask(m: np.ndarray) -> tuple[float, float, float, float] | None:
    ys, xs = np.nonzero(m)
    if len(xs) < 50:
        return None
    return ((xs.min() + xs.max()) / 2.0, (ys.min() + ys.max()) / 2.0,
            max(2.0, (xs.max() - xs.min()) / 2.0), max(2.0, (ys.max() - ys.min()) / 2.0))


def _detect_lens_regions(rgb: np.ndarray) -> tuple[list[np.ndarray], str]:
    """Return the two lens-opening masks (source pixel coords) and the detection mode.

    mode 'holes'  : lens openings are enclosed white areas inside the rim / lens outline
    mode 'edges'  : tinted sunglasses - smooth lens regions bounded by strong edges
    mode 'none'   : side / strongly angled shot or no usable lens boundary
    """
    h, w = rgb.shape[:2]
    mn = rgb.min(2)
    chroma = rgb.max(2) - mn
    soft = _clean_components((mn < 249) | (chroma > 8), min_area=30)
    ys, xs = np.nonzero(soft)
    if len(xs) == 0:
        return [], "none"
    fx = (xs.min() + xs.max()) / 2.0
    barrier = ndi.binary_dilation(soft, iterations=2)
    filled = ndi.binary_fill_holes(barrier)
    holes = filled & ~barrier
    hl, hn = ndi.label(holes)
    left_mask = np.zeros((h, w), bool)
    right_mask = np.zeros((h, w), bool)
    if hn:
        hareas = ndi.sum(holes, hl, index=np.arange(1, hn + 1))
        for i in range(1, hn + 1):
            if hareas[i - 1] < 0.0015 * h * w:
                continue
            m = hl == i
            cy, cx = np.nonzero(m)
            if cx.mean() < fx:
                left_mask |= m
            else:
                right_mask |= m
    groups = []
    for m in (left_mask, right_mask):
        if m.sum() < 0.015 * h * w:
            continue
        hm = _hull(m)
        bb = _bbox_of_mask(hm)
        if bb is None:
            continue
        _, _, rx, ry = bb
        if not (0.09 * w < rx < 0.24 * w and 0.12 * h < ry < 0.52 * h):
            continue
        groups.append(hm)
    if len(groups) >= 2:
        return groups, "holes"
    # tinted-lens fallback: smooth regions bounded by strong edges
    gray = cv2.cvtColor(rgb.astype(np.uint8), cv2.COLOR_RGB2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blur, 16, 45)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)
    passable = (edges == 0) & filled
    plat, pn = ndi.label(passable)
    found_l = found_r = None
    if pn:
        pareas = ndi.sum(passable, plat, index=np.arange(1, pn + 1))
        for i in np.argsort(-pareas)[:12]:
            if pareas[i] < 0.02 * h * w:
                break
            m = plat == (i + 1)
            cy, cx = np.nonzero(m)
            bb = _bbox_of_mask(m)
            if bb is None:
                continue
            _, _, rx, ry = bb
            if not (0.08 * w < rx < 0.26 * w and 0.10 * h < ry < 0.55 * h):
                continue
            if cx.mean() < fx and found_l is None:
                found_l = _hull(m)
            elif cx.mean() > fx and found_r is None:
                found_r = _hull(m)
            if found_l is not None and found_r is not None:
                break
    if found_l is not None and found_r is not None:
        return [found_l, found_r], "edges"
    return [], "none"


def segment_front(rgb: np.ndarray) -> tuple[np.ndarray, list[tuple[float, float, float, float]], str]:
    """Front photo -> RGBA cutout array, lens ellipses (source px), lens mode."""
    h, w = rgb.shape[:2]
    a_soft = _alpha_from_rgb(rgb)
    solid = _clean_components(a_soft > 0.55, min_area=100)
    alpha = np.where(solid, np.clip(a_soft * 1.25, 0, 1), 0.0)
    lens_ms, mode = _detect_lens_regions(rgb)
    regs: list[tuple[float, float, float, float]] = []
    if len(lens_ms) >= 2:
        lens_ms.sort(key=lambda m: np.nonzero(m)[1].mean())
        for m in lens_ms:
            md = ndi.binary_dilation(m, iterations=2)
            alpha[md] = 0.0
        lens_ms = [ndi.binary_dilation(m, iterations=1) for m in lens_ms]
        for m in lens_ms:
            e = _bbox_of_mask(m)
            if e:
                regs.append(e)
    # drop isolated specks
    fg = alpha > 0.25
    lab, n = ndi.label(fg, structure=np.ones((3, 3), int))
    if n:
        areas = ndi.sum(fg, lab, index=np.arange(1, n + 1))
        keep = np.zeros(n + 1, bool)
        keep[1:] = areas >= max(40, 0.00008 * h * w)
        alpha[~keep[lab]] = 0.0
    out = np.dstack([rgb.astype(np.uint8), (alpha * 255).astype(np.uint8)])
    return out, regs, mode


# ---------------------------------------------------------------------------
# normalisation to the 1200x600 try-on canvas
# ---------------------------------------------------------------------------
def normalize_cutout(rgba: np.ndarray, regions: list[tuple[float, float, float, float]],
                     shape: str) -> tuple[Image.Image, list[dict], str, dict]:
    """Scale frame to 1120 px wide, centre lenses in 1200x600; return canvas + regions."""
    im = Image.fromarray(rgba, "RGBA")
    a = rgba[:, :, 3]
    ys, xs = np.nonzero(a >= 96)
    if len(xs) == 0:
        ys, xs = np.nonzero(a > 0)
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
    bw = x1 - x0 + 1
    bh = y1 - y0 + 1
    scale = min(FRAME_WIDTH_PX / max(1, bw), (OUT_H - 24) / max(1, bh))
    pad = 16
    cb = (max(0, x0 - pad), max(0, y0 - pad), min(im.width, x1 + pad + 1), min(im.height, y1 + pad + 1))
    crop = im.crop(cb)
    nw, nh = max(1, int(round(crop.width * scale))), max(1, int(round(crop.height * scale)))
    resized = crop.resize((nw, nh), Image.LANCZOS)
    canvas = Image.new("RGBA", (OUT_W, OUT_H), (0, 0, 0, 0))
    ox, oy = (OUT_W - nw) // 2, (OUT_H - nh) // 2
    canvas.paste(resized, (ox, oy))
    sx, sy = nw / crop.width, nh / crop.height
    out_regs = []
    for (cx_s, cy_s, rx_s, ry_s) in regions:
        out_regs.append({
            "cx": ((cx_s - cb[0]) * sx + ox) / OUT_W,
            "cy": ((cy_s - cb[1]) * sy + oy) / OUT_H,
            "rx": rx_s * sx / OUT_W,
            "ry": ry_s * sy / OUT_H,
        })
    source = "measured"
    if len(out_regs) >= 2:
        out_regs.sort(key=lambda r: r["cx"])
        lens_cy = (min(r["cy"] - r["ry"] for r in out_regs) + max(r["cy"] + r["ry"] for r in out_regs)) / 2 * OUT_H
        shift = max(-110, min(110, int(round(OUT_H / 2 - lens_cy))))
        if shift:
            moved = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            moved.paste(canvas, (0, shift))
            canvas = moved
            for r in out_regs:
                r["cy"] += shift / OUT_H
    else:
        dx, rx, ry, cy = LENS_PRIORS.get(shape, LENS_PRIORS["square"])
        out_regs = [
            {"cx": 0.5 - dx, "cy": cy, "rx": rx, "ry": ry},
            {"cx": 0.5 + dx, "cy": cy, "rx": rx, "ry": ry},
        ]
        source = "prior"
    for r in out_regs:
        for k in ("cx", "cy", "rx", "ry"):
            r[k] = round(float(r[k]), 4)
    info = {
        "source_bbox": [cb[0], cb[1], cb[2], cb[3]],
        "source_width_px": int(im.width),
        "source_height_px": int(im.height),
        "normalisation_scale": round(float(scale), 5),
        "canvas_offset": [int(ox), int(oy)],
        "source_crop_size": [crop.width, crop.height],
    }
    return canvas, out_regs, source, info


def lens_mask_image(regions: list[dict]) -> Image.Image:
    """Opaque white ellipses for the two lens openings on a transparent canvas."""
    arr = np.zeros((OUT_H, OUT_W, 4), np.uint8)
    for r in regions:
        cx, cy = r["cx"] * OUT_W, r["cy"] * OUT_H
        rx, ry = max(1.0, r["rx"] * OUT_W), max(1.0, r["ry"] * OUT_H)
        x0, x1 = max(0, int(cx - rx)), min(OUT_W, int(cx + rx) + 1)
        y0, y1 = max(0, int(cy - ry)), min(OUT_H, int(cy + ry) + 1)
        yy, xx = np.ogrid[y0:y1, x0:x1]
        inside = ((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2 <= 1.0
        arr[y0:y1, x0:x1][inside] = (255, 255, 255, 255)
    return Image.fromarray(arr, "RGBA")


# ---------------------------------------------------------------------------
# geometry measurements (same formulas as the 59-frame renderer)
# ---------------------------------------------------------------------------
def _lens_masks_from_regions(regions: list[dict], size: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
    w, h = size
    half = w // 2
    left = np.zeros((h, half), dtype=np.uint8)
    right = np.zeros((h, half), dtype=np.uint8)
    for i, r in enumerate(sorted(regions, key=lambda r: r["cx"])[:2]):
        target = left if i == 0 else right
        cx_px = r["cx"] * w
        cx = cx_px if i == 0 else cx_px - half
        cy, rx, ry = r["cy"] * h, max(1.0, r["rx"] * w), max(1.0, r["ry"] * h)
        y0, y1 = max(0, int(cy - ry)), min(h, int(cy + ry) + 1)
        x0, x1 = max(0, int(cx - rx)), min(half, int(cx + rx) + 1)
        if x1 <= x0 or y1 <= y0:
            continue
        yy, xx = np.ogrid[y0:y1, x0:x1]
        inside = ((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2 <= 1.0
        target[y0:y1, x0:x1] = inside.astype(np.uint8)
    return left, right


def _bbox_of(mask: np.ndarray):
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())


def _boundary_points(mask: np.ndarray, limit: int = 900) -> np.ndarray:
    m = mask.astype(bool)
    er = m & np.roll(m, 1, 0) & np.roll(m, -1, 0) & np.roll(m, 1, 1) & np.roll(m, -1, 1)
    b = m & ~er
    ys, xs = np.nonzero(b)
    if len(xs) > limit:
        idx = np.linspace(0, len(xs) - 1, limit).astype(int)
        xs, ys = xs[idx], ys[idx]
    return np.stack([xs, ys], axis=1).astype(float)


def _fit_superellipse(points: np.ndarray, bb) -> tuple[float, float]:
    x0, y0, x1, y1 = bb
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    a, b = max(1.0, (x1 - x0) / 2), max(1.0, (y1 - y0) / 2)
    u = np.clip(np.abs((points[:, 0] - cx) / a), 0, 0.995)
    v = np.clip(np.abs((points[:, 1] - cy) / b), 0, 0.995)
    best_n, best_err = 2.4, 1e9
    for n in np.arange(1.6, 5.61, 0.05):
        err = float(np.mean(np.abs(u ** n + v ** n - 1.0)))
        if err < best_err:
            best_err, best_n = err, float(n)
    return round(best_n, 2), round(best_err, 4)


def _frame_upsweep(alpha: np.ndarray, rb_full) -> float | None:
    cx = (rb_full[0] + rb_full[2]) / 2
    a = max(1.0, (rb_full[2] - rb_full[0]) / 2)
    sil = alpha >= 128
    top: dict[int, int] = {}
    for x in range(max(0, int(cx - 0.95 * a)), min(alpha.shape[1], int(cx + 0.95 * a) + 1)):
        ys = np.nonzero(sil[:, x])[0]
        if len(ys):
            top[x] = int(ys.min())
    inner = [top[x] for x in top if cx - 0.9 * a <= x <= cx - 0.66 * a]
    outer = [top[x] for x in top if cx + 0.66 * a <= x <= cx + 0.9 * a]
    if len(inner) < 6 or len(outer) < 6:
        return None
    dy = statistics.median(inner) - statistics.median(outer)
    return round(math.degrees(math.atan2(dy, 0.75 * a)), 1)


def _radial_descriptor(mask: np.ndarray, bb, bins: int = 16) -> list[float]:
    pts = _boundary_points(mask, 1200)
    if len(pts) < 10:
        return [0.0] * bins
    x0, y0, x1, y1 = bb
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    dx, dy = pts[:, 0] - cx, pts[:, 1] - cy
    ang = (np.arctan2(dy, dx) + 2 * np.pi) % (2 * np.pi)
    r = np.hypot(dx, dy)
    out = []
    for i in range(bins):
        ang0, ang1 = 2 * np.pi * i / bins, 2 * np.pi * (i + 1) / bins
        sel = (ang >= ang0) & (ang < ang1)
        out.append(float(np.max(r[sel])) if np.any(sel) else float(np.median(r)))
    mean_r = max(1e-6, statistics.mean(out))
    return [round(v / mean_r, 4) for v in out]


def measure_cutout(im: Image.Image, regions: list[dict], frame_w_mm: float) -> dict:
    """Geometry measurements over the right lens opening and frame silhouette."""
    alpha = np.array(im)[:, :, 3].astype(float)
    left, right = _lens_masks_from_regions(regions, (OUT_W, OUT_H))
    lb, rb = _bbox_of(left), _bbox_of(right)
    if not lb or not rb:
        return {"ok": False, "lens_pixels": 0}
    rb_full = (rb[0] + OUT_W // 2, rb[1], rb[2] + OUT_W // 2, rb[3])
    lb_full = lb
    pts = _boundary_points(right)
    n_fit, err = _fit_superellipse(pts, rb)
    ups = _frame_upsweep(alpha, rb_full)
    if ups is None:
        ups = 0.0
    rw, rh = rb_full[2] - rb_full[0] + 1, rb_full[3] - rb_full[1] + 1
    cx = (rb_full[0] + rb_full[2]) // 2
    cy = (rb_full[1] + rb_full[3]) // 2
    opaque = alpha >= 150

    def run_len(vals):
        c = 0
        for v in vals:
            if v:
                c += 1
            elif c:
                break
        return c

    top_th = run_len(opaque[max(0, rb_full[1] - 80): rb_full[1], cx][::-1])
    bot_th = run_len(opaque[rb_full[3] + 1: min(OUT_H, rb_full[3] + 80), cx])
    left_th = run_len(opaque[cy, max(0, rb_full[0] - 80): rb_full[0]][::-1])
    right_th = run_len(opaque[cy, rb_full[2] + 1: min(OUT_W, rb_full[2] + 80)])
    samples = [v for v in (top_th, bot_th, left_th, right_th) if 0 < v < 78]
    rim_px = statistics.median(samples) if samples else 0
    cols = np.nonzero((alpha >= 96).any(axis=0))[0]
    frame_px = (cols.max() - cols.min() + 1) if len(cols) else FRAME_WIDTH_PX
    mm_per_px = frame_w_mm / frame_px
    lens_area = int(left.sum() + right.sum())
    half = OUT_W // 2
    lens_alpha_vals = np.concatenate([alpha[:, :half][left.astype(bool)], alpha[:, half:][right.astype(bool)]])
    return {
        "ok": True,
        "superellipse_n": n_fit,
        "superellipse_fit_error": err,
        "aspect_ratio": round(rw / max(1, rh), 3),
        "upsweep_deg": round(float(ups), 1),
        "rim_thickness_mm": round(rim_px * mm_per_px, 2) if rim_px else None,
        "lens_pixels": lens_area,
        "lens_opening_alpha_ratio": round(float(np.mean(lens_alpha_vals) / 255.0), 3),
        "contour_embedding_vector": _radial_descriptor(right, rb),
        "lens_bbox": {"left": list(lb_full), "right": list(rb_full)},
        "px_per_mm": round(1.0 / mm_per_px, 4) if mm_per_px else None,
    }


# ---------------------------------------------------------------------------
# colour sampling + hinges
# ---------------------------------------------------------------------------
def sample_frame_color(canvas: Image.Image) -> dict:
    """Median sRGB of the opaque frame pixels, plus measured opacity."""
    arr = np.asarray(canvas).astype(float)
    a = arr[:, :, 3]
    sel = a >= 128
    if sel.sum() < 100:
        sel = a >= 32
    if sel.sum() == 0:
        return {"hex": None, "alpha": None, "coverage": 0.0}
    pix = arr[sel][:, :3]
    # weight by alpha so anti-aliased fringes don't wash the colour out
    w = a[sel] / 255.0
    order = np.argsort(pix.sum(axis=1))
    cum = np.cumsum(w[order])
    median_idx = order[np.searchsorted(cum, cum[-1] / 2.0)]
    hexv = rgb_to_hex(pix[median_idx])
    alpha_measured = float(np.mean(a[sel]) / 255.0)
    return {
        "hex": hexv,
        "alpha": round(alpha_measured, 3),
        "coverage": round(float(sel.mean()), 4),
    }


def sample_temple_photo(rgb: np.ndarray) -> str | None:
    """Sample the ear-hook ends of the side product shot (same rule as build_temple_data.py)."""
    h, w = rgb.shape[:2]
    border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
    if (border.min(axis=1) > 225).mean() < 0.85:
        return None
    sat = rgb.max(axis=2) - rgb.min(axis=2)
    bg = (rgb.min(axis=2) > 238) & (sat < 12)
    fg = ~bg
    ys, xs = np.where(fg)
    if len(xs) < 500:
        return None
    x0, x1 = np.percentile(xs, 0.3), np.percentile(xs, 99.7)
    y0, y1 = np.percentile(ys, 1.0), np.percentile(ys, 99.5)
    fg2 = fg.copy()
    fg2[: int(y0), :] = False
    fg2[int(y1):, :] = False
    fg2[:, : int(x0)] = False
    fg2[:, int(x1):] = False
    bw = x1 - x0
    strip = max(6, int(bw * 0.045))
    samples = []
    for a, b in ((x0, x0 + strip), (x1 - strip, x1)):
        sub = fg2[:, int(a): int(b)]
        yy, xx = np.where(sub)
        # drop bottom-right watermark text pixels in the strips
        keep = ~((yy > 0.84 * h) & (int(a) + xx > 0.56 * w))
        yy, xx = yy[keep], xx[keep]
        if len(yy) >= 25:
            samples.append(np.median(rgb[yy, int(a) + xx], axis=0))
    if not samples:
        return None
    col = np.mean(samples, axis=0)
    if col.min() > 242:
        return None
    return rgb_to_hex(col)


def sample_lens_tint(rgb: np.ndarray, regions_px: list[tuple[float, float, float, float]],
                     is_sun: bool) -> dict:
    """Lens colour + opacity from the source photo inside the lens openings."""
    if not regions_px:
        return {"hex": "#ffffff" if not is_sun else None, "alpha": 0.0, "sampled": False}
    h, w = rgb.shape[:2]
    mx = np.zeros((h, w), bool)
    yy, xx = np.mgrid[0:h, 0:w]
    for cx, cy, rx, ry in regions_px:
        mx |= ((xx - cx) / max(1.0, rx * 0.8)) ** 2 + ((yy - cy) / max(1.0, ry * 0.8)) ** 2 <= 1.0
    pix = rgb[mx]
    if len(pix) < 50:
        return {"hex": "#ffffff" if not is_sun else None, "alpha": 0.0, "sampled": False}
    mn = pix.min(axis=1)
    chroma = pix.max(axis=1) - mn
    # lens pixels are non-white (white = opening / clear lens)
    lens_pix = pix[(mn < 235) | (chroma > 10)]
    if not is_sun and (len(lens_pix) < 0.25 * len(pix)):
        return {"hex": "#ffffff", "alpha": 0.0, "sampled": True}
    if len(lens_pix) < 0.25 * len(pix):
        return {"hex": "#ffffff" if not is_sun else None, "alpha": 0.0, "sampled": False}
    med = np.median(lens_pix, axis=0)
    lum = (0.2126 * med[0] + 0.7152 * med[1] + 0.0722 * med[2]) / 255.0
    alpha = round(max(0.0, min(0.9, 1.0 - lum)) if is_sun else 0.0, 2)
    return {"hex": rgb_to_hex(med), "alpha": alpha, "sampled": True}


def find_hinges(canvas: Image.Image) -> list[list[float]]:
    """Left/right hinge points as canvas fractions (outer-most opaque column, upper band)."""
    a = np.asarray(canvas)[:, :, 3] > 40
    ys, xs = np.where(a)
    if len(xs) == 0:
        return [[0.05, 0.4], [0.95, 0.4]]
    left, right = int(xs.min()), int(xs.max())
    band = max(4, int(round(OUT_W * 0.006)))
    out = []
    for x_a, x_b in ((left, left + band), (right - band + 1, right + 1)):
        sub = a[:, max(0, x_a): min(OUT_W, x_b)]
        yy, xx = np.where(sub)
        if len(yy) == 0:
            out.append([round((x_a + x_b) / 2 / OUT_W, 4), 0.4])
            continue
        # hinge sits in the upper-middle part of the outermost strip
        yy_top = yy[yy <= np.percentile(yy, 60)]
        cy = float(np.median(yy_top)) if len(yy_top) else float(np.median(yy))
        cx = (x_a + x_b) / 2.0
        out.append([round(cx / OUT_W, 4), round(cy / OUT_H, 4)])
    return out


def proxy_embedding(shape: str, mat_fam: str, hex_primary: str, hex_secondary: str, past: float,
                    aspect: float, superellipse_n: float, upsweep: float, is_sun: bool) -> list[float]:
    """24-dim deterministic visual proxy (same construction as the 59-frame builder)."""
    lab1 = hex_to_lab(hex_primary)
    lab2 = hex_to_lab(hex_secondary)
    shapes = ["round", "oval", "square", "rectangle", "cat-eye", "aviator", "geometric", "clubmaster"]
    shape_key_map = {"wayfarer": "square"}
    sk = shape_key_map.get(shape, shape)
    onehot = [1.0 if s == sk else 0.0 for s in shapes]
    mat_w = {"acetate": 0.8, "italian acetate": 0.8, "tr90": 0.3, "stainless steel": 0.9, "metal": 0.9,
             "titanium": 0.7, "mixed": 0.6}.get(mat_fam, 0.5)
    vals = [
        lab1[0] / 100.0, lab1[1] / 80.0, lab1[2] / 80.0,
        lab2[0] / 100.0, lab2[1] / 80.0, lab2[2] / 80.0,
        past, float(is_sun), min(1.5, aspect) / 1.5, float(superellipse_n) / 6.0,
        max(0.0, min(1.0, upsweep / 25.0)),
    ] + onehot + [mat_w] + [0.0]  # padded to 24 below
    vals = [round(float(v), 4) for v in vals]
    while len(vals) < 24:
        vals.append(0.0)
    return vals[:24]
