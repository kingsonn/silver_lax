export type ColorSwatch = { name?: string; hex?: string; colorCode?: string };

/** One lens opening as an ellipse in image-width/height fractions. */
export type LensEllipse = { cx: number; cy: number; rx: number; ry: number };

/** Temple arm (hinge to ear) data, built from the scraped product attributes. */
export type TempleSpec = {
  hex: string;
  alpha: number;
  metal: boolean;
  pattern?: "tortoise" | null;
  thicknessMm: number;
  lengthMm: number;
  materialFamily?: string;
  colorName?: string;
  colorSource?: string;
  colorNote?: string;
};

export type CatalogItem = {
  id: string;
  code: string;
  name: string;
  shape: string;
  color: string;
  image: string;
  /** fraction of the outer-eye-corner distance the frame image should span */
  fit?: number;
  /** vertical nudge in units of frame width (negative = up) */
  lift?: number;
  /** both lens openings (left, right) exported by the renderer */
  lenses?: LensEllipse[];
  /** left/right hinge anchor points in frame-image fractions [x, y] */
  hinges?: [number, number][];
  temple?: TempleSpec;
  brand?: string;
  collection?: string;
  category?: string;
  material?: string;
  materialFamily?: string;
  rimType?: string;
  colorHex?: string;
  templeColor?: string;
  templeHex?: string;
  lensColor?: string;
  lensTintAlpha?: number;
  gender?: string;
  dimensions?: string;
  dimensionsNotation?: string;
  frameWidthMm?: number;
  lensWidthMm?: number;
  lensHeightMm?: number;
  bridgeMm?: number;
  templeMm?: number;
  weightGrams?: number;
  frameSize?: string;
  price?: number;
  mrp?: number;
  currency?: string;
  discountPct?: number | null;
  rating?: number | null;
  ratingCount?: number | null;
  reviewCount?: number | null;
  inStock?: boolean;
  stockBadge?: string;
  badges?: string[];
  includedLens?: string;
  tags?: string[];
  swatchCount?: number;
  colorSwatches?: ColorSwatch[];
  productUrl?: string;
  source?: string;
  imageSource?: string;
  pastelness?: number;
  superellipseN?: number;
  upsweepDeg?: number;
};

export async function loadCatalog(): Promise<CatalogItem[]> {
  const res = await fetch("/api/frames?lite=1");
  if (!res.ok) throw new Error("frames API failed to load");
  const data = await res.json();
  const items: CatalogItem[] = data.frames ?? data;
  if (!Array.isArray(items)) throw new Error("frames API did not return a list of frames");
  return items;
}
