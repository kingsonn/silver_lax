import type { CatalogItem } from "./catalog";

export type RGB = [number, number, number];
export type Lab = { L: number; a: number; b: number };

export type FaceShape =
  | "oval"
  | "round"
  | "square"
  | "heart"
  | "oblong"
  | "diamond"
  | "triangle";

export type SkinDepth = "very light" | "light" | "medium" | "tan" | "deep" | "rich";
export type Undertone = "warm" | "neutral" | "cool";

export type SkinTone = {
  rgb: RGB;
  lab: Lab;
  depth: SkinDepth;
  ita: number;
  undertone: Undertone;
  warmth: number;
  chroma: number;
  confidence: number;
};

export type SceneColor = {
  rgb: RGB;
  lab: Lab;
  chroma: number;
  hue: number;
  warmth: number;
  lightness: number;
  confidence: number;
  label?: string;
};

export type PaletteProfile = {
  contrast: number;
  warmth: number;
  chroma: number;
  label: string;
};

export type AppearanceProfile = {
  faceShape: FaceShape;
  shapeConfidence: number;
  ratios: {
    lengthWidth: number;
    jawCheek: number;
    foreheadCheek: number;
  };
  faceWidthMm: number;
  faceLengthMm: number;
  skin: SkinTone;
  hair: SceneColor | null;
  outfit: SceneColor | null;
  palette: PaletteProfile;
  traits: string[];
  observedAt: number;
};

export type ColorGroup =
  | "dark"
  | "earth"
  | "metal-warm"
  | "metal-cool"
  | "blue"
  | "green"
  | "red"
  | "purple"
  | "pink"
  | "clear"
  | "grey"
  | "other";

export type StyleVector = {
  warm: number;
  bold: number;
  classic: number;
  playful: number;
  minimal: number;
};

export type FrameFeatures = {
  shape: string;
  colorGroup: ColorGroup;
  rim: "Rimless" | "Half Rim" | "Full Rim";
  material: "acetate" | "metal" | "mixed" | "plastic";
  metal: boolean;
  category: "Sunglasses" | "Eyeglasses";
  lab: Lab;
  chroma: number;
  warmth: number;
  hue: number;
  contrastWithSkin: number;
  frameWidthMm: number;
  lensHeightMm: number;
  lensWidthMm: number;
  boldness: number;
  boldClass: "light" | "medium" | "bold";
  style: StyleVector;
  inStock: boolean;
};

export type PreferenceEvent = {
  itemId: string;
  weight?: number;
};

export type ScoreBreakdown = {
  fitShape: number;
  fitSize: number;
  harmony: number;
  style: number;
  preference: number;
  quality: number;
};

export type Recommendation = {
  item: CatalogItem;
  itemIndex: number;
  id: string;
  score: number;
  matchPct: number;
  breakdown: ScoreBreakdown;
  reasons: string[];
  pinned: boolean;
};

export type RankOptions = {
  events?: PreferenceEvent[];
  limit?: number;
  pinnedId?: string | null;
};

const TAU = Math.PI * 2;

export function clamp(v: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, v));
}

export function smoothstep(edge0: number, edge1: number, x: number): number {
  const t = clamp((x - edge0) / (edge1 - edge0), 0, 1);
  return t * t * (3 - 2 * t);
}

function gauss(x: number, mu: number, sigma: number): number {
  const d = (x - mu) / sigma;
  return Math.exp(-0.5 * d * d);
}

function round3(v: number): number {
  return Math.round(v * 1000) / 1000;
}

export function hexToRgb(hex: string | undefined): RGB | null {
  if (!hex) return null;
  let h = hex.trim().replace(/^#/, "");
  h = h.replace(/^([0-9a-f])([0-9a-f])([0-9a-f])$/i, "$1$1$2$2$3$3");
  if (!/^[0-9a-f]{6}$/i.test(h)) return null;
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
}

function srgbToLinear(c: number): number {
  const v = c / 255;
  return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
}

/** CIELAB (D65) from 8-bit sRGB, used for perceptual skin/frame comparisons. */
export function rgbToLab(rgb: RGB): Lab {
  const r = srgbToLinear(rgb[0]);
  const g = srgbToLinear(rgb[1]);
  const b = srgbToLinear(rgb[2]);
  const x = (r * 0.4124564 + g * 0.3575761 + b * 0.1804375) / 0.95047;
  const y = r * 0.2126729 + g * 0.7151522 + b * 0.072175;
  const z = (r * 0.0193339 + g * 0.119192 + b * 0.9503041) / 1.08883;
  const f = (t: number) => (t > 0.008856 ? Math.cbrt(t) : 7.787 * t + 16 / 116);
  const fx = f(x);
  const fy = f(y);
  const fz = f(z);
  return { L: 116 * fy - 16, a: 500 * (fx - fy), b: 200 * (fy - fz) };
}

export function deltaE(a: Lab, b: Lab): number {
  return Math.hypot(a.L - b.L, a.a - b.a, a.b - b.b);
}

export function labChroma(lab: Lab): number {
  return Math.hypot(lab.a, lab.b);
}

export function labHue(lab: Lab): number {
  const deg = (Math.atan2(lab.b, lab.a) * 180) / Math.PI;
  return deg < 0 ? deg + 360 : deg;
}

/** -1 = cool/rosy, +1 = warm/golden. Neutral colours have little chroma. */
export function labWarmth(lab: Lab): number {
  const chroma = labChroma(lab);
  if (chroma < 4) return 0;
  return clamp((lab.b - 0.7 * lab.a) / chroma, -1, 1);
}

function skinDepthFromIta(ita: number): SkinDepth {
  if (ita >= 55) return "very light";
  if (ita >= 41) return "light";
  if (ita >= 28) return "medium";
  if (ita >= 10) return "tan";
  if (ita >= -30) return "deep";
  return "rich";
}

function undertoneFromWarmth(warmth: number): Undertone {
  if (warmth > 0.12) return "warm";
  if (warmth < -0.08) return "cool";
  return "neutral";
}

/** Individual Typology Angle: objective lightness of skin from CIELAB. */
export function itaFromLab(lab: Lab): number {
  return (Math.atan((lab.L - 50) / Math.max(lab.b, 1)) * 180) / Math.PI;
}

export function describeSkin(rgb: RGB, confidence: number): SkinTone {
  const lab = rgbToLab(rgb);
  const ita = itaFromLab(lab);
  const warmth = labWarmth(lab);
  return {
    rgb,
    lab,
    depth: skinDepthFromIta(ita),
    ita,
    undertone: undertoneFromWarmth(warmth),
    warmth,
    chroma: labChroma(lab),
    confidence: clamp(confidence, 0, 1),
  };
}

export function describeSceneColor(rgb: RGB, confidence: number, label?: string): SceneColor {
  const lab = rgbToLab(rgb);
  return {
    rgb,
    lab,
    chroma: labChroma(lab),
    hue: labHue(lab),
    warmth: labWarmth(lab),
    lightness: lab.L / 100,
    confidence: clamp(confidence, 0, 1),
    label,
  };
}

export function describePalette(
  skin: SkinTone,
  hair: SceneColor | null,
  outfit: SceneColor | null
): PaletteProfile {
  const contrasts: { value: number; weight: number }[] = [];
  if (hair) contrasts.push({ value: clamp(Math.abs(hair.lab.L - skin.lab.L) / 68, 0, 1), weight: 0.55 });
  if (outfit) contrasts.push({ value: clamp(Math.abs(outfit.lab.L - skin.lab.L) / 68, 0, 1), weight: 0.45 });
  const contrast = contrasts.length
    ? contrasts.reduce((sum, c) => sum + c.value * c.weight, 0) /
      contrasts.reduce((sum, c) => sum + c.weight, 0)
    : 0.48;

  let warmSum = skin.warmth * 0.55;
  let warmWeight = 0.55;
  if (hair) {
    warmSum += hair.warmth * 0.15;
    warmWeight += 0.15;
  }
  if (outfit && outfit.chroma > 10) {
    warmSum += outfit.warmth * 0.3;
    warmWeight += 0.3;
  }
  const warmth = clamp(warmSum / warmWeight, -1, 1);

  const chromaParts = [clamp(skin.chroma / 48, 0, 1) * 0.35];
  let chromaWeight = 0.35;
  if (outfit) {
    chromaParts.push(clamp(outfit.chroma / 55, 0, 1) * 0.45);
    chromaWeight += 0.45;
  }
  if (hair) {
    chromaParts.push(clamp(hair.chroma / 45, 0, 1) * 0.2);
    chromaWeight += 0.2;
  }
  const chroma = clamp(chromaParts.reduce((a, b) => a + b, 0) / chromaWeight, 0, 1);

  const temperature = warmth > 0.12 ? "Warm" : warmth < -0.08 ? "Cool" : "Neutral";
  const contrastWord = contrast > 0.55 ? "high contrast" : contrast < 0.3 ? "soft contrast" : "balanced contrast";
  return { contrast, warmth, chroma, label: `${temperature} · ${contrastWord}` };
}

export function traitsForProfile(profile: Omit<AppearanceProfile, "traits">): string[] {
  const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
  const traits = [`${cap(profile.faceShape)} face`, `${cap(profile.skin.undertone)} undertone`];
  if (profile.outfit?.label) traits.push(`${cap(profile.outfit.label)} outfit`);
  else traits.push(profile.palette.label);
  return traits;
}

const COLOR_FALLBACK: Record<string, string> = {
  black: "#1b1b1e",
  brown: "#5b3b27",
  tortoise: "#6b452a",
  blue: "#2d4d78",
  transparent: "#d7d8d5",
  clear: "#d7d8d5",
  crystal: "#dfe2e2",
  gunmetal: "#4b4f57",
  gold: "#c6a04a",
  silver: "#b8bdc3",
  red: "#9f2d35",
  gray: "#73777e",
  grey: "#73777e",
  purple: "#5d3e86",
  green: "#315c46",
  pink: "#cf8b9c",
  yellow: "#cfae3f",
  orange: "#c46a31",
  cream: "#e7dcc6",
  white: "#eeede8",
  olive: "#69683f",
  rose: "#c98d7b",
  maroon: "#6f2630",
  teal: "#2b6264",
  beige: "#c8b08e",
  multicolour: "#7e658b",
  multi: "#7e658b",
};

function frameRgb(item: CatalogItem): RGB {
  const hex = hexToRgb(item.colorHex) ?? hexToRgb(item.templeHex);
  if (hex) return hex;
  const name = (item.color ?? "").toLowerCase();
  for (const [key, value] of Object.entries(COLOR_FALLBACK)) {
    if (name.includes(key)) {
      const rgb = hexToRgb(value);
      if (rgb) return rgb;
    }
  }
  return [65, 63, 66];
}

export function frameColorGroup(name: string, lab: Lab): ColorGroup {
  const n = name.toLowerCase();
  if (/transparent|clear|crystal|white|ivory|cream/.test(n)) return "clear";
  if (/tortoise/.test(n)) return "earth";
  if (/gold|bronze|copper|rose gold/.test(n)) return "metal-warm";
  if (/silver|gunmetal|steel|chrome/.test(n)) return "metal-cool";
  if (/black|ebony|jet/.test(n)) return "dark";
  if (/brown|amber|coffee|beige|tan|khaki|olive|wood/.test(n)) return "earth";
  if (/grey|gray|smoke/.test(n)) return "grey";
  if (/blue|navy|indigo|teal|turquoise/.test(n)) return "blue";
  if (/green|emerald|mint/.test(n)) return "green";
  if (/purple|violet|lilac|lavender/.test(n)) return "purple";
  if (/pink|rose|blush|magenta/.test(n)) return "pink";
  if (/red|maroon|burgundy|crimson/.test(n)) return "red";
  const chroma = labChroma(lab);
  if (chroma < 7) return lab.L < 30 ? "dark" : lab.L > 78 ? "clear" : "grey";
  const h = labHue(lab);
  if (h < 20 || h >= 340) return "red";
  if (h < 55) return "earth";
  if (h < 105) return "earth";
  if (h < 170) return "green";
  if (h < 260) return "blue";
  if (h < 320) return "purple";
  return "pink";
}

function materialClass(item: CatalogItem): FrameFeatures["material"] {
  const m = (item.materialFamily ?? item.material ?? "").toLowerCase();
  if (/titanium|steel|metal|alloy|aluminium|aluminum/.test(m) && !/mixed/.test(m)) return "metal";
  if (/mixed|acetate_metal|combination/.test(m)) return "mixed";
  if (/acetate/.test(m)) return "acetate";
  return "plastic";
}

function rimOf(item: CatalogItem): FrameFeatures["rim"] {
  if (item.rimType === "Rimless") return "Rimless";
  if (item.rimType === "Half Rim") return "Half Rim";
  return "Full Rim";
}

/** Observable frame attributes only; gender and other sensitive catalog fields are deliberately ignored. */
export function frameFeatures(item: CatalogItem, skin?: SkinTone): FrameFeatures {
  const rgb = frameRgb(item);
  const lab = rgbToLab(rgb);
  const chroma = labChroma(lab);
  const warmth = labWarmth(lab);
  const hue = labHue(lab);
  const colorGroup = frameColorGroup(item.color ?? "", lab);
  const shape = (item.shape ?? "rectangle").toLowerCase();
  const rim = rimOf(item);
  const material = materialClass(item);
  const metal = material === "metal" || material === "mixed";
  const category = item.category === "Sunglasses" ? "Sunglasses" : "Eyeglasses";
  const frameWidthMm = item.frameWidthMm && item.frameWidthMm > 80 ? item.frameWidthMm : 140;
  const lensHeightMm = item.lensHeightMm && item.lensHeightMm > 15 ? item.lensHeightMm : 38;
  const lensWidthMm = item.lensWidthMm && item.lensWidthMm > 25 ? item.lensWidthMm : 50;
  const chromaNorm = clamp(chroma / 55, 0, 1);
  const sizeNorm = clamp((lensHeightMm - 28) / 26, 0, 1);
  const isAcetate = material === "acetate" || material === "plastic";
  const boldness = clamp(
    (rim === "Full Rim" ? 0.42 : rim === "Half Rim" ? 0.22 : 0.04) +
      (isAcetate ? 0.2 : metal ? 0.04 : 0.1) +
      chromaNorm * 0.18 +
      sizeNorm * 0.16 +
      (colorGroup === "dark" ? 0.08 : 0),
    0,
    1
  );
  const boldClass = boldness < 0.38 ? "light" : boldness > 0.64 ? "bold" : "medium";
  const shapePlayful: Record<string, number> = {
    "cat-eye": 0.95,
    round: 0.85,
    geometric: 0.82,
    oval: 0.62,
    aviator: 0.68,
    clubmaster: 0.5,
    rectangle: 0.38,
    square: 0.3,
  };
  const shapeClassic: Record<string, number> = {
    rectangle: 0.86,
    square: 0.8,
    oval: 0.9,
    clubmaster: 0.94,
    aviator: 0.82,
    round: 0.66,
    "cat-eye": 0.68,
    geometric: 0.46,
  };
  const classicColor =
    colorGroup === "dark" || colorGroup === "earth" || colorGroup === "metal-warm" || colorGroup === "metal-cool" ? 0.16 : 0;
  const style: StyleVector = {
    warm: chroma < 5 ? 0.5 : clamp((warmth + 1) / 2, 0, 1),
    bold: boldness,
    classic: clamp((shapeClassic[shape] ?? 0.65) * 0.72 + classicColor + (rim === "Full Rim" ? 0.06 : 0), 0, 1),
    playful: clamp((shapePlayful[shape] ?? 0.5) * 0.6 + chromaNorm * 0.28 + (colorGroup === "clear" ? 0.1 : 0), 0, 1),
    minimal: clamp(
      (rim === "Rimless" ? 0.62 : rim === "Half Rim" ? 0.38 : 0.18) +
        (metal ? 0.16 : 0) +
        (chromaNorm < 0.18 ? 0.14 : 0) +
        (1 - sizeNorm) * 0.08,
      0,
      1
    ),
  };
  const contrastWithSkin = skin ? clamp(Math.abs(lab.L - skin.lab.L) / 68, 0, 1) : 0.5;
  return {
    shape,
    colorGroup,
    rim,
    material,
    metal,
    category,
    lab,
    chroma,
    warmth,
    hue,
    contrastWithSkin,
    frameWidthMm,
    lensHeightMm,
    lensWidthMm,
    boldness,
    boldClass,
    style,
    inStock: item.inStock !== false,
  };
}

const SHAPE_FIT: Record<FaceShape, Record<string, number>> = {
  round: { rectangle: 0.95, square: 0.9, geometric: 0.94, clubmaster: 0.9, "cat-eye": 0.82, oval: 0.68, aviator: 0.67, round: 0.35 },
  square: { round: 0.95, oval: 0.94, aviator: 0.9, "cat-eye": 0.84, geometric: 0.62, clubmaster: 0.5, rectangle: 0.48, square: 0.38 },
  oval: { rectangle: 0.88, square: 0.86, round: 0.88, oval: 0.86, "cat-eye": 0.86, aviator: 0.86, geometric: 0.85, clubmaster: 0.86 },
  heart: { round: 0.95, oval: 0.95, aviator: 0.92, clubmaster: 0.72, geometric: 0.68, "cat-eye": 0.65, square: 0.65, rectangle: 0.62 },
  oblong: { square: 0.95, round: 0.92, aviator: 0.9, rectangle: 0.9, "cat-eye": 0.88, geometric: 0.88, clubmaster: 0.82, oval: 0.8 },
  diamond: { "cat-eye": 0.95, oval: 0.94, round: 0.9, aviator: 0.86, geometric: 0.72, clubmaster: 0.7, rectangle: 0.65, square: 0.65 },
  triangle: { "cat-eye": 0.95, clubmaster: 0.92, aviator: 0.88, oval: 0.8, round: 0.78, geometric: 0.72, rectangle: 0.68, square: 0.65 },
};

function fitShapeScore(shape: FaceShape, f: FrameFeatures): number {
  let score = SHAPE_FIT[shape][f.shape] ?? 0.72;
  const rimlessHelpful = shape === "heart" || shape === "diamond" || shape === "triangle" || shape === "oblong";
  if (rimlessHelpful && f.rim === "Rimless") score += 0.05;
  if (shape === "round" && f.shape === "round") score -= 0.04;
  if (shape === "oblong" && f.lensHeightMm >= 42) score += 0.04;
  if (shape === "heart" && f.rim === "Full Rim" && f.boldness > 0.72) score -= 0.05;
  if (shape === "oval" && f.shape === "rectangle" && f.frameWidthMm < 132) score -= 0.08;
  return clamp(score, 0, 1);
}

function fitSizeScore(profile: AppearanceProfile, f: FrameFeatures): number {
  const targetWidth = profile.faceWidthMm + 3 + (profile.faceShape === "oblong" ? 2 : 0);
  const widthScore = Math.exp(-0.5 * Math.pow((f.frameWidthMm - targetWidth) / 6.5, 2));
  const idealHeight = clamp(profile.faceLengthMm * 0.29, 34, 48);
  const heightScore = Math.exp(-0.5 * Math.pow((f.lensHeightMm - idealHeight) / 9, 2));
  const narrowPenalty = f.frameWidthMm < profile.faceWidthMm - 8 ? 0.12 : 0;
  return clamp(0.58 * widthScore + 0.42 * heightScore - narrowPenalty, 0, 1);
}

function harmonyScore(profile: AppearanceProfile, f: FrameFeatures): number {
  const skin = profile.skin;
  const desiredContrast = clamp(0.24 + 0.56 * profile.palette.contrast, 0.22, 0.82);
  const contrastFit = clamp(1 - Math.abs(f.contrastWithSkin - desiredContrast) * 1.65, 0, 1);

  const frameIsNeutral = f.chroma < 9;
  const undertoneFit = frameIsNeutral
    ? 0.74
    : clamp(1 - Math.abs(f.warmth - skin.warmth) / 1.55, 0, 1);

  let outfitFit = 0.5;
  if (profile.outfit) {
    const outfit = profile.outfit;
    if (outfit.chroma < 12) {
      outfitFit = f.chroma < 14 ? 0.78 : 0.58;
    } else if (frameIsNeutral) {
      outfitFit = 0.7;
    } else {
      const hueGap = Math.abs(((f.hue - outfit.hue + 540) % 360) - 180);
      const echo = 0.5 + 0.5 * Math.cos((hueGap * Math.PI) / 180);
      outfitFit = clamp(0.68 * echo + 0.32 * contrastFit, 0, 1);
    }
  }

  const deepSkin = skin.depth === "deep" || skin.depth === "rich";
  const richness = deepSkin ? (f.chroma > 12 || f.lab.L > 48 ? 0.08 : -0.05) : 0;
  const targetWeight = profile.outfit ? 0.2 : 0;
  const harmonicWeight = 1 - 0.42 - 0.33 - targetWeight;
  return clamp(
    contrastFit * harmonicWeight + undertoneFit * 0.33 + outfitFit * targetWeight + richness,
    0,
    1
  );
}

function styleTarget(profile: AppearanceProfile): StyleVector {
  const outfitChroma = profile.outfit ? clamp(profile.outfit.chroma / 55, 0, 1) : 0.3;
  const angular = profile.faceShape === "square" || profile.faceShape === "diamond";
  const roundish = profile.faceShape === "round" || profile.faceShape === "heart";
  return {
    warm: clamp(0.5 + 0.34 * profile.palette.warmth + (profile.outfit ? profile.outfit.warmth * 0.14 : 0), 0.1, 0.9),
    bold: clamp(0.3 + 0.42 * profile.palette.contrast + 0.24 * outfitChroma + (angular ? 0.06 : 0), 0.15, 0.9),
    classic: clamp(0.7 - 0.22 * outfitChroma + (profile.faceShape === "oval" ? 0.06 : 0), 0.25, 0.9),
    playful: clamp(0.24 + 0.42 * outfitChroma + (roundish ? 0.08 : 0), 0.12, 0.86),
    minimal: clamp(0.68 - 0.22 * profile.palette.contrast - 0.22 * outfitChroma, 0.18, 0.88),
  };
}

const STYLE_WEIGHTS: Record<keyof StyleVector, number> = {
  warm: 0.24,
  bold: 0.22,
  classic: 0.18,
  playful: 0.16,
  minimal: 0.2,
};

function styleScore(profile: AppearanceProfile, f: FrameFeatures): number {
  const target = styleTarget(profile);
  let gap = 0;
  for (const key of Object.keys(STYLE_WEIGHTS) as (keyof StyleVector)[]) {
    gap += Math.abs(f.style[key] - target[key]) * STYLE_WEIGHTS[key];
  }
  return clamp(1 - gap / 0.62, 0, 1);
}

type PreferenceDim = "shape" | "rim" | "color" | "material" | "bold" | "category";

const PREF_DIMS: { key: PreferenceDim; weight: number; universe: string[] }[] = [
  { key: "shape", weight: 0.3, universe: ["rectangle", "square", "cat-eye", "round", "geometric", "aviator", "clubmaster", "oval"] },
  { key: "color", weight: 0.24, universe: ["dark", "earth", "metal-warm", "metal-cool", "blue", "green", "red", "purple", "pink", "clear", "grey", "other"] },
  { key: "rim", weight: 0.14, universe: ["Full Rim", "Half Rim", "Rimless"] },
  { key: "material", weight: 0.1, universe: ["acetate", "metal", "plastic", "mixed"] },
  { key: "bold", weight: 0.12, universe: ["light", "medium", "bold"] },
  { key: "category", weight: 0.1, universe: ["Eyeglasses", "Sunglasses"] },
];

function prefValue(dim: PreferenceDim, f: FrameFeatures): string {
  if (dim === "shape") return f.shape;
  if (dim === "rim") return f.rim;
  if (dim === "color") return f.colorGroup;
  if (dim === "material") return f.material;
  if (dim === "bold") return f.boldClass;
  return f.category;
}

type PreferenceModel = {
  counts: Record<PreferenceDim, Map<string, number>>;
  total: number;
  top: { dim: PreferenceDim; value: string; lift: number } | null;
};

function buildPreferenceModel(events: PreferenceEvent[], featuresById: Map<string, FrameFeatures>): PreferenceModel | null {
  const valid = events.filter((e) => featuresById.has(e.itemId));
  if (valid.length === 0) return null;
  const counts: Record<PreferenceDim, Map<string, number>> = {
    shape: new Map(),
    rim: new Map(),
    color: new Map(),
    material: new Map(),
    bold: new Map(),
    category: new Map(),
  };
  let total = 0;
  valid.forEach((event, i) => {
    const age = valid.length - 1 - i;
    const w = (event.weight ?? 1) * Math.pow(0.82, age);
    const f = featuresById.get(event.itemId)!;
    total += w;
    for (const dim of PREF_DIMS) {
      const m = counts[dim.key];
      const key = prefValue(dim.key, f);
      m.set(key, (m.get(key) ?? 0) + w);
    }
  });
  const alpha = 0.75;
  let top: PreferenceModel["top"] = null;
  for (const dim of PREF_DIMS) {
    for (const [value, count] of counts[dim.key]) {
      const k = dim.universe.length;
      const lift = (k * (count + alpha)) / (total + alpha * k);
      if (lift > 1.25 && (!top || lift > top.lift)) top = { dim: dim.key, value, lift };
    }
  }
  return { counts, total, top };
}

function preferenceScore(model: PreferenceModel | null, f: FrameFeatures): number {
  if (!model) return 0.5;
  const alpha = 0.75;
  let sum = 0;
  for (const dim of PREF_DIMS) {
    const k = dim.universe.length;
    const count = model.counts[dim.key].get(prefValue(dim.key, f)) ?? 0;
    const lift = (k * (count + alpha)) / (model.total + alpha * k);
    sum += clamp(lift / 2, 0, 1) * dim.weight;
  }
  return clamp(sum, 0, 1);
}

function qualityScore(item: CatalogItem, f: FrameFeatures): number {
  if (!f.inStock) return 0.08;
  const swatches = clamp((item.swatchCount ?? item.colorSwatches?.length ?? 1) / 8, 0, 1);
  const opticalBias = f.category === "Sunglasses" ? -0.3 : 0.04;
  return clamp(0.76 + swatches * 0.14 + (item.productUrl ? 0.1 : 0) + opticalBias, 0, 1);
}

function cap(s: string): string {
  return s.charAt(0).toUpperCase() + s.slice(1);
}

const PREF_LABELS: Record<PreferenceDim, Record<string, string>> = {
  shape: {
    rectangle: "rectangular",
    square: "square",
    "cat-eye": "cat-eye",
    round: "round",
    geometric: "geometric",
    aviator: "aviator",
    clubmaster: "browline",
    oval: "oval",
  },
  color: {
    dark: "black",
    earth: "earthy",
    "metal-warm": "gold",
    "metal-cool": "silver",
    blue: "blue",
    green: "green",
    red: "red",
    purple: "purple",
    pink: "pink",
    clear: "clear",
    grey: "grey",
    other: "tonal",
  },
  rim: { "Full Rim": "full-rim", "Half Rim": "half-rim", Rimless: "rimless" },
  material: { acetate: "acetate", metal: "metal", plastic: "lightweight plastic", mixed: "mixed-material" },
  bold: { light: "lightweight", medium: "medium-weight", bold: "bold" },
  category: { Eyeglasses: "eyeglasses", Sunglasses: "sunglasses" },
};

function reasonForPreference(model: PreferenceModel | null): string | null {
  if (!model?.top || model.total < 1) return null;
  const label = PREF_LABELS[model.top.dim][model.top.value] ?? model.top.value;
  if (model.top.dim === "shape") return `You keep choosing ${label} frames`;
  if (model.top.dim === "color") return `You keep choosing ${label} tones`;
  if (model.top.dim === "rim") return `You prefer ${label} frames`;
  if (model.top.dim === "bold") return `You lean toward ${label} frames`;
  return `You keep choosing ${label}`;
}

function isAngularShape(shape: string): boolean {
  return shape === "rectangle" || shape === "square" || shape === "geometric" || shape === "clubmaster";
}

function buildReasons(
  item: CatalogItem,
  f: FrameFeatures,
  profile: AppearanceProfile,
  b: ScoreBreakdown,
  prefModel: PreferenceModel | null
): string[] {
  const candidates: { text: string; value: number }[] = [];
  const color = (item.color ?? "neutral").toLowerCase();

  if (b.preference > 0 && prefModel?.top && prefValue(prefModel.top.dim, f) === prefModel.top.value) {
    const pref = reasonForPreference(prefModel);
    if (pref) candidates.push({ text: pref, value: 0.7 + b.preference * 0.3 });
  }
  if (b.fitShape >= 0.72) {
    let text: string;
    if (profile.faceShape === "round" && isAngularShape(f.shape)) text = `Angular shape defines your round face`;
    else if (profile.faceShape === "square" && !isAngularShape(f.shape)) text = `Soft curve balances your square face`;
    else if (profile.faceShape === "heart" || profile.faceShape === "diamond") text = `Keeps the focus on your eyes`;
    else if (profile.faceShape === "oblong") text = `Adds width across your oblong face`;
    else text = `Balances your ${profile.faceShape} face proportions`;
    candidates.push({ text, value: b.fitShape });
  }
  if (b.fitSize >= 0.76) {
    candidates.push({
      text: `${Math.round(f.frameWidthMm)} mm width suits your ${Math.round(profile.faceWidthMm)} mm face`,
      value: b.fitSize + 0.04,
    });
  }
  if (b.harmony >= 0.68) {
    let text = `${cap(color)} complements your ${profile.skin.undertone} undertone`;
    const outfit = profile.outfit;
    if (outfit && outfit.chroma >= 12) {
      const hueGap = Math.abs(((f.hue - outfit.hue + 540) % 360) - 180);
      if (f.chroma >= 10 && hueGap <= 45) text = `Echoes the ${outfit.label ?? "colour"} in your outfit`;
    }
    if (text.startsWith(cap(color)) && f.chroma >= 10) {
      if (profile.skin.undertone === "warm" && f.warmth > 0.08) text = `Warm ${color} flatters your warm undertone`;
      else if (profile.skin.undertone === "cool" && f.warmth < -0.08) text = `Cool ${color} sharpens your cool undertone`;
      else if (profile.palette.contrast > 0.58 && f.contrastWithSkin > 0.55) text = `Strong contrast gives your face definition`;
      else if (profile.palette.contrast < 0.32 && f.contrastWithSkin < 0.42) text = `Soft contrast keeps your look effortless`;
    }
    candidates.push({ text, value: b.harmony });
  }
  if (b.style >= 0.68) {
    const target = styleTarget(profile);
    let text = "Fits the palette and mood of your outfit";
    if (f.style.minimal > 0.7 && target.minimal > 0.55) text = "Slim profile matches your clean, minimal vibe";
    else if (f.boldness > 0.64 && target.bold > 0.6) text = "Bold frame matches your high-contrast look";
    else if (f.style.playful > 0.65 && target.playful > 0.52) text = "Playful shape picks up your outfit's colour";
    else if (f.style.classic > 0.78 && target.classic > 0.62) text = "Classic shape works with your balanced features";
    candidates.push({ text, value: b.style });
  }
  candidates.sort((a, b) => b.value - a.value || a.text.localeCompare(b.text));
  return candidates.slice(0, 3).map((c) => c.text);
}

export function diversityVector(f: FrameFeatures): number[] {
  const shapes = ["rectangle", "square", "cat-eye", "round", "geometric", "aviator", "clubmaster", "oval"];
  const colors: ColorGroup[] = ["dark", "earth", "metal-warm", "metal-cool", "blue", "green", "red", "purple", "pink", "clear", "grey", "other"];
  const rims = ["Rimless", "Half Rim", "Full Rim"];
  const v = new Array<number>(8 + 12 + 3 + 1 + 1 + 1 + 2).fill(0);
  let o = 0;
  v[o + Math.max(0, shapes.indexOf(f.shape))] = 1.05;
  o += shapes.length;
  v[o + Math.max(0, colors.indexOf(f.colorGroup))] = 0.95;
  o += colors.length;
  v[o + Math.max(0, rims.indexOf(f.rim))] = 0.55;
  o += rims.length;
  v[o++] = f.metal ? 0.5 : 0;
  v[o++] = f.boldness * 0.6;
  const lensNorm = clamp((f.lensHeightMm - 28) / 26, 0, 1);
  v[o++] = lensNorm * 0.5;
  v[o + (f.category === "Sunglasses" ? 1 : 0)] = 0.35;
  return v;
}

export function cosine(a: number[], b: number[]): number {
  let dot = 0;
  let na = 0;
  let nb = 0;
  for (let i = 0; i < a.length; i++) {
    dot += a[i] * b[i];
    na += a[i] * a[i];
    nb += b[i] * b[i];
  }
  return dot / (Math.sqrt(na * nb) || 1);
}

export type ScoredCandidate = {
  item: CatalogItem;
  itemIndex: number;
  id: string;
  score: number;
  breakdown: ScoreBreakdown;
  features: FrameFeatures;
  vec: number[];
};

/**
 * Score every catalogue item for one appearance profile, best first.
 *
 * Score = geometric/size fit + CIELAB colour harmony + palette-derived style prior
 * + decayed preference affinity (when events are given) + availability.
 */
export function scoreCandidates(
  items: CatalogItem[],
  profile: AppearanceProfile,
  events: PreferenceEvent[] = []
): ScoredCandidate[] {
  const features = items.map((item) => frameFeatures(item, profile.skin));
  const featuresById = new Map<string, FrameFeatures>();
  items.forEach((item, i) => featuresById.set(item.id, features[i]));
  const prefModel = buildPreferenceModel(events, featuresById);
  const hasPref = prefModel !== null;
  const W = {
    fitShape: 0.25,
    fitSize: 0.13,
    harmony: 0.24,
    style: 0.14,
    preference: hasPref ? 0.19 : 0,
    quality: 0.05,
  };
  const baseSum = W.fitShape + W.fitSize + W.harmony + W.style + W.quality;
  const norm = baseSum + W.preference;

  const scored = items.map((item, itemIndex) => {
    const f = features[itemIndex];
    const breakdown: ScoreBreakdown = {
      fitShape: fitShapeScore(profile.faceShape, f),
      fitSize: fitSizeScore(profile, f),
      harmony: harmonyScore(profile, f),
      style: styleScore(profile, f),
      preference: hasPref ? preferenceScore(prefModel, f) : 0.5,
      quality: qualityScore(item, f),
    };
    const score =
      (breakdown.fitShape * W.fitShape +
        breakdown.fitSize * W.fitSize +
        breakdown.harmony * W.harmony +
        breakdown.style * W.style +
        breakdown.preference * W.preference +
        breakdown.quality * W.quality) /
      norm;
    return {
      item,
      itemIndex,
      id: item.id,
      score,
      breakdown,
      features: f,
      vec: diversityVector(f),
    };
  });

  scored.sort((a, b) => b.score - a.score || a.id.localeCompare(b.id));
  return scored;
}

/**
 * Rank the catalogue for one appearance profile.
 *
 * Top-1 is the best fit; the other nine are selected with Maximal Marginal Relevance
 * so near-duplicates do not crowd out equally relevant but visually distinct options.
 */
export function rankFrames(
  items: CatalogItem[],
  profile: AppearanceProfile,
  opts: RankOptions = {}
): Recommendation[] {
  const limit = Math.max(1, opts.limit ?? 10);
  const scored = scoreCandidates(items, profile, opts.events ?? []);
  if (scored.length === 0) return [];
  const featuresById = new Map<string, FrameFeatures>();
  scored.forEach((s) => featuresById.set(s.id, s.features));
  const prefModel = buildPreferenceModel(opts.events ?? [], featuresById);
  const minScore = scored[scored.length - 1].score;
  const maxScore = scored[0].score;
  const span = Math.max(1e-6, maxScore - minScore);
  const relevance = (s: number) => (s - minScore) / span;

  const chosen: typeof scored = [scored[0]];
  const used = new Set<string>([scored[0].id]);
  const lambda = 0.72;

  while (chosen.length < Math.min(limit, scored.length)) {
    let best: (typeof scored)[number] | null = null;
    let bestMmr = -Infinity;
    for (const cand of scored) {
      if (used.has(cand.id)) continue;
      let maxSim = 0;
      for (const pick of chosen) maxSim = Math.max(maxSim, cosine(cand.vec, pick.vec));
      const mmr = lambda * relevance(cand.score) - (1 - lambda) * maxSim;
      if (mmr > bestMmr + 1e-9 || (Math.abs(mmr - bestMmr) <= 1e-9 && best && cand.score > best.score)) {
        bestMmr = mmr;
        best = cand;
      }
    }
    if (!best) break;
    chosen.push(best);
    used.add(best.id);
  }

  let pinnedId: string | null = null;
  if (opts.pinnedId && featuresById.has(opts.pinnedId) && !used.has(opts.pinnedId)) {
    const pinned = scored.find((s) => s.id === opts.pinnedId);
    if (pinned) {
      pinnedId = pinned.id;
      if (chosen.length >= limit) chosen[chosen.length - 1] = pinned;
      else chosen.push(pinned);
    }
  } else if (opts.pinnedId && used.has(opts.pinnedId)) {
    pinnedId = opts.pinnedId;
  }

  return chosen.map((s, i) => ({
    item: s.item,
    itemIndex: s.itemIndex,
    id: s.id,
    score: round3(s.score),
    matchPct: Math.round(clamp(55 + s.score * 45, 55, 98)),
    breakdown: {
      fitShape: round3(s.breakdown.fitShape),
      fitSize: round3(s.breakdown.fitSize),
      harmony: round3(s.breakdown.harmony),
      style: round3(s.breakdown.style),
      preference: round3(s.breakdown.preference),
      quality: round3(s.breakdown.quality),
    },
    reasons: buildReasons(s.item, s.features, profile, s.breakdown, prefModel),
    pinned: s.id === pinnedId,
  }));
}

/** Soft face-shape classifier from MediaPipe landmark proportions. */
export function classifyFaceShape(ratios: AppearanceProfile["ratios"]): { shape: FaceShape; confidence: number } {
  const { lengthWidth: l, jawCheek: j, foreheadCheek: f } = ratios;
  const broadJaw = smoothstep(0.78, 0.9, j);
  const narrowJaw = 1 - smoothstep(0.72, 0.84, j);
  const broadForehead = smoothstep(0.8, 0.92, f);
  const narrowForehead = 1 - smoothstep(0.76, 0.88, f);
  const longFace = smoothstep(1.4, 1.56, l);
  const shortFace = 1 - smoothstep(1.28, 1.4, l);
  const veryShort = 1 - smoothstep(1.2, 1.32, l);

  const scores: Record<FaceShape, number> = {
    oval: gauss(l, 1.4, 0.15) * gauss(j, 0.8, 0.1) * (0.45 + 0.55 * gauss(f, 0.87, 0.1)),
    round: gauss(l, 1.25, 0.1) * (0.35 + 0.65 * broadJaw) * (0.5 + 0.5 * gauss(f, 0.86, 0.1)),
    square: gauss(l, 1.31, 0.12) * broadJaw * (0.35 + 0.65 * (1 - narrowForehead)) * (1 - 0.7 * longFace),
    heart: gauss(l, 1.4, 0.15) * (0.25 + 0.75 * narrowJaw) * (0.3 + 0.7 * broadForehead) * (1 - 0.85 * longFace),
    oblong: (0.25 + 0.75 * longFace) * (0.55 + 0.45 * gauss(j, 0.78, 0.12)),
    diamond: gauss(l, 1.38, 0.14) * (0.2 + 0.8 * narrowJaw) * (0.25 + 0.75 * narrowForehead) * (1 - 0.85 * longFace),
    triangle: (0.35 + 0.65 * shortFace) * (0.3 + 0.7 * broadJaw) * (0.25 + 0.75 * narrowForehead) * (1 - 0.8 * veryShort),
  };
  const sorted = (Object.keys(scores) as FaceShape[]).sort((a, b) => scores[b] - scores[a]);
  const top = sorted[0];
  const margin = clamp(scores[top] - scores[sorted[1]], 0, 0.5);
  const confidence = clamp(0.56 + margin * 1.1, 0.56, 0.94);
  return { shape: top, confidence };
}

export const FACE_SHAPE_LABELS: Record<FaceShape, string> = {
  oval: "Oval",
  round: "Round",
  square: "Square",
  heart: "Heart",
  oblong: "Oblong",
  diamond: "Diamond",
  triangle: "Triangle",
};
