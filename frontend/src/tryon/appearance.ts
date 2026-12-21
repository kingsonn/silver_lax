import type { Landmark, Placement } from "./face";
import {
  classifyFaceShape,
  clamp,
  deltaE,
  describePalette,
  describeSceneColor,
  describeSkin,
  labChroma,
  labHue,
  rgbToLab,
  traitsForProfile,
  type AppearanceProfile,
  type RGB,
  type SceneColor,
  type SkinTone,
} from "./recommend";

type Pt = { x: number; y: number };
type Patch = { rgb: RGB; coverage: number; pixels: number };

const AVG_IPD_MM = 63;
let scratch: HTMLCanvasElement | null = null;

function median(values: number[]): number {
  if (!values.length) return 0;
  const s = [...values].sort((a, b) => a - b);
  return s[s.length >> 1];
}

function medianRgb(pixels: RGB[]): RGB | null {
  if (!pixels.length) return null;
  return [
    Math.round(median(pixels.map((p) => p[0]))),
    Math.round(median(pixels.map((p) => p[1]))),
    Math.round(median(pixels.map((p) => p[2]))),
  ];
}

function dist(a: Pt, b: Pt): number {
  return Math.hypot(a.x - b.x, a.y - b.y);
}

function point(lm: Landmark[], i: number, W: number, H: number): Pt | null {
  const p = lm[i];
  if (!p) return null;
  return { x: p.x * W, y: p.y * H };
}

function samplePatch(
  data: Uint8ClampedArray,
  W: number,
  H: number,
  cx: number,
  cy: number,
  rx: number,
  ry: number,
  accept?: (r: number, g: number, b: number, x: number, y: number) => boolean
): Patch {
  const x0 = Math.max(0, Math.floor(cx - rx));
  const x1 = Math.min(W - 1, Math.ceil(cx + rx));
  const y0 = Math.max(0, Math.floor(cy - ry));
  const y1 = Math.min(H - 1, Math.ceil(cy + ry));
  const pixels: RGB[] = [];
  let total = 0;
  const step = Math.max(1, Math.round(Math.max(rx, ry) / 24));
  for (let y = y0; y <= y1; y += step) {
    for (let x = x0; x <= x1; x += step) {
      const nx = (x - cx) / Math.max(rx, 1);
      const ny = (y - cy) / Math.max(ry, 1);
      if (nx * nx + ny * ny > 1) continue;
      total++;
      const o = (y * W + x) * 4;
      const r = data[o];
      const g = data[o + 1];
      const b = data[o + 2];
      if (accept && !accept(r, g, b, x, y)) continue;
      pixels.push([r, g, b]);
    }
  }
  const rgb = medianRgb(pixels);
  return { rgb: rgb ?? [0, 0, 0], coverage: total ? pixels.length / total : 0, pixels: pixels.length };
}

function combinePatches(patches: Patch[]): RGB | null {
  const usable = patches.filter((p) => p.rgb && p.coverage >= 0.2 && p.pixels >= 12);
  if (!usable.length) return null;
  return medianRgb(usable.map((p) => p.rgb));
}

function faceWidthEstimate(lm: Landmark[], W: number, H: number): number {
  const cheekL = point(lm, 234, W, H);
  const cheekR = point(lm, 454, W, H);
  if (!cheekL || !cheekR) return 138;
  const cheek = dist(cheekL, cheekR);
  let ipd = 0;
  const irisL = point(lm, 468, W, H);
  const irisR = point(lm, 473, W, H);
  if (irisL && irisR) ipd = dist(irisL, irisR);
  if (!ipd) {
    const lOuter = point(lm, 33, W, H);
    const lInner = point(lm, 133, W, H);
    const rInner = point(lm, 362, W, H);
    const rOuter = point(lm, 263, W, H);
    if (lOuter && lInner && rInner && rOuter) {
      ipd = dist(
        { x: (lOuter.x + lInner.x) / 2, y: (lOuter.y + lInner.y) / 2 },
        { x: (rOuter.x + rInner.x) / 2, y: (rOuter.y + rInner.y) / 2 }
      );
    }
  }
  if (!ipd || ipd < 8) return 138;
  return clamp((cheek / ipd) * AVG_IPD_MM, 108, 168);
}

function colourName(rgb: RGB): string {
  const lab = rgbToLab(rgb);
  const chroma = labChroma(lab);
  const hue = labHue(lab);
  if (chroma < 10) {
    if (lab.L > 86) return "white";
    if (lab.L < 22) return "black";
    if (lab.L < 46) return "charcoal";
    if (lab.L < 68) return "grey";
    return "cream";
  }
  if (hue < 20 || hue >= 345) return lab.L > 62 ? "pink" : lab.L < 38 ? "burgundy" : "red";
  if (hue < 55) return lab.L > 68 ? "tan" : lab.L < 38 ? "brown" : "rust";
  if (hue < 100) return lab.L > 74 ? "cream" : "olive";
  if (hue < 165) return "green";
  if (hue < 245) return lab.L < 34 ? "navy" : "blue";
  if (hue < 305) return "purple";
  return "pink";
}

function hairColour(data: Uint8ClampedArray, W: number, H: number, lm: Landmark[], skin: SkinTone, faceW: number, faceH: number): SceneColor | null {
  const top = point(lm, 10, W, H);
  if (!top) return null;
  const patches: Patch[] = [];
  patches.push(samplePatch(data, W, H, top.x, top.y - faceH * 0.055, faceW * 0.17, faceH * 0.035));
  const templeL = point(lm, 127, W, H);
  const templeR = point(lm, 356, W, H);
  if (templeL) patches.push(samplePatch(data, W, H, templeL.x - faceW * 0.04, templeL.y - faceH * 0.07, faceW * 0.075, faceH * 0.055));
  if (templeR) patches.push(samplePatch(data, W, H, templeR.x + faceW * 0.04, templeR.y - faceH * 0.07, faceW * 0.075, faceH * 0.055));
  const usable = patches.filter((p) => p.coverage >= 0.2);
  if (!usable.length) return null;
  const distanceFromSkin = (p: Patch) => deltaE(rgbToLab(p.rgb), skin.lab);
  const topUsable = usable[0];
  const chosen =
    topUsable && distanceFromSkin(topUsable) >= 9
      ? topUsable
      : [...usable].sort((a, b) => distanceFromSkin(b) - distanceFromSkin(a))[0];
  const gap = distanceFromSkin(chosen);
  if (gap < 8) return null;
  return describeSceneColor(chosen.rgb, clamp(chosen.coverage * smoothGap(gap), 0.15, 0.9));
}

function smoothGap(deltaEValue: number): number {
  return clamp((deltaEValue - 6) / 35, 0.35, 1);
}

function outfitColour(
  data: Uint8ClampedArray,
  W: number,
  H: number,
  lm: Landmark[],
  skin: SkinTone,
  faceW: number,
  faceH: number
): SceneColor | null {
  const chin = point(lm, 152, W, H);
  const top = point(lm, 10, W, H);
  if (!chin || !top) return null;
  const cx = (chin.x + top.x) / 2;
  const x0 = Math.max(0, Math.floor(cx - faceW * 0.82));
  const x1 = Math.min(W - 1, Math.ceil(cx + faceW * 0.82));
  const y0 = Math.max(0, Math.floor(chin.y + faceH * 0.28));
  const y1 = Math.min(H - 1, Math.ceil(chin.y + faceH * 1.0));
  if (x1 - x0 < 12 || y1 - y0 < 12) return null;

  const bins = new Map<number, { count: number; pixels: RGB[] }>();
  let total = 0;
  let nonSkin = 0;
  const step = Math.max(2, Math.round(faceW / 90));
  for (let y = y0; y <= y1; y += step) {
    for (let x = x0; x <= x1; x += step) {
      total++;
      const o = (y * W + x) * 4;
      const r = data[o];
      const g = data[o + 1];
      const b = data[o + 2];
      const lab = rgbToLab([r, g, b]);
      if (deltaE(lab, skin.lab) < 13) continue;
      if (lab.L < 4 || lab.L > 97) continue;
      nonSkin++;
      const key = ((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4);
      let bin = bins.get(key);
      if (!bin) {
        bin = { count: 0, pixels: [] };
        bins.set(key, bin);
      }
      bin.count++;
      if (bin.pixels.length < 600) bin.pixels.push([r, g, b]);
    }
  }
  if (!total || nonSkin / total < 0.08) return null;
  const topBins = [...bins.values()].sort((a, b) => b.count - a.count).slice(0, 2);
  const rgb = medianRgb(topBins.flatMap((b) => b.pixels));
  if (!rgb) return null;
  const coverage = nonSkin / total;
  return describeSceneColor(rgb, clamp(coverage * 2.2, 0.2, 0.9), colourName(rgb));
}

export function faceShapeFromLandmarks(lm: Landmark[], W: number, H: number): AppearanceProfile["ratios"] {
  const cheekL = point(lm, 234, W, H);
  const cheekR = point(lm, 454, W, H);
  const jawL = point(lm, 172, W, H);
  const jawR = point(lm, 397, W, H);
  const browL = point(lm, 21, W, H);
  const browR = point(lm, 251, W, H);
  const top = point(lm, 10, W, H);
  const chin = point(lm, 152, W, H);
  if (!cheekL || !cheekR || !jawL || !jawR || !browL || !browR || !top || !chin) {
    return { lengthWidth: 1.4, jawCheek: 0.8, foreheadCheek: 0.86 };
  }
  const cheek = Math.max(1, dist(cheekL, cheekR));
  return {
    lengthWidth: clamp(dist(top, chin) / cheek, 0.95, 1.95),
    jawCheek: clamp(dist(jawL, jawR) / cheek, 0.5, 1.2),
    foreheadCheek: clamp(dist(browL, browR) / cheek, 0.55, 1.2),
  };
}

/**
 * Analyse one detected face: landmark proportions for face shape and estimated
 * width, CIELAB samples for skin, hair and the dominant non-skin colour below
 * the chin (outfit). Runs entirely in the browser; no frame leaves the device.
 */
export function analyseAppearance(
  source: CanvasImageSource,
  sourceW: number,
  sourceH: number,
  landmarks: Landmark[],
  placement: Placement,
  observedAt = Date.now()
): AppearanceProfile | null {
  if (!sourceW || !sourceH || landmarks.length < 468) return null;
  const maxSide = 360;
  const scale = Math.min(1, maxSide / Math.max(sourceW, sourceH));
  const W = Math.max(1, Math.round(sourceW * scale));
  const H = Math.max(1, Math.round(sourceH * scale));
  if (!scratch) scratch = document.createElement("canvas");
  if (scratch.width !== W || scratch.height !== H) {
    scratch.width = W;
    scratch.height = H;
  }
  const ctx = scratch.getContext("2d", { willReadFrequently: true });
  if (!ctx) return null;
  try {
    ctx.drawImage(source, 0, 0, W, H);
  } catch {
    return null;
  }
  let data: Uint8ClampedArray;
  try {
    data = ctx.getImageData(0, 0, W, H).data;
  } catch {
    return null;
  }

  const top = point(landmarks, 10, W, H);
  const glabella = point(landmarks, 168, W, H);
  const cheekLm = point(landmarks, 50, W, H);
  const cheekRm = point(landmarks, 280, W, H);
  const cheekEdgeL = point(landmarks, 234, W, H);
  const cheekEdgeR = point(landmarks, 454, W, H);
  const chin = point(landmarks, 152, W, H);
  if (!top || !glabella || !cheekLm || !cheekRm || !cheekEdgeL || !cheekEdgeR || !chin) return null;
  const faceW = dist(cheekEdgeL, cheekEdgeR);
  const faceH = Math.max(1, dist(top, chin));
  if (faceW < W * 0.08 || faceH < H * 0.08) return null;

  const skinOk = (r: number, g: number, b: number) => {
    const luma = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    return luma > 28 && luma < 248;
  };
  const foreheadY = top.y + (glabella.y - top.y) * 0.42;
  const foreheadX = top.x + (glabella.x - top.x) * 0.42;
  const skinPatches = [
    samplePatch(data, W, H, foreheadX, foreheadY, faceW * 0.16, faceH * 0.06, skinOk),
    samplePatch(data, W, H, cheekLm.x, cheekLm.y, faceW * 0.1, faceH * 0.055, skinOk),
    samplePatch(data, W, H, cheekRm.x, cheekRm.y, faceW * 0.1, faceH * 0.055, skinOk),
  ];
  const skinRgb = combinePatches(skinPatches);
  if (!skinRgb) return null;
  const coverage = skinPatches.reduce((sum, p) => sum + p.coverage, 0) / skinPatches.length;
  const patchLabs = skinPatches.filter((p) => p.coverage >= 0.2).map((p) => rgbToLab(p.rgb));
  const agreement = patchLabs.length > 1
    ? clamp(1 - (Math.max(...patchLabs.map((l) => l.L)) - Math.min(...patchLabs.map((l) => l.L))) / 40, 0, 1)
    : 0.6;
  const skin = describeSkin(skinRgb, clamp(0.55 + coverage * 0.3 + agreement * 0.15, 0.3, 0.98));

  const ratios = faceShapeFromLandmarks(landmarks, W, H);
  const { shape, confidence } = classifyFaceShape(ratios);
  const faceWidthMm = faceWidthEstimate(landmarks, W, H);
  const faceLengthMm = faceWidthMm * ratios.lengthWidth;
  const hair = hairColour(data, W, H, landmarks, skin, faceW, faceH);
  const outfit = outfitColour(data, W, H, landmarks, skin, faceW, faceH);
  const palette = describePalette(skin, hair, outfit);
  const base = {
    faceShape: shape,
    shapeConfidence: confidence,
    ratios,
    faceWidthMm,
    faceLengthMm,
    skin,
    hair,
    outfit,
    palette,
    observedAt,
  };
  void placement;
  return { ...base, traits: traitsForProfile(base) };
}
