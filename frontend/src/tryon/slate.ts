import type { CatalogItem } from "./catalog";
import type { DnaPick } from "../chat/types";
import {
  clamp,
  cosine,
  scoreCandidates,
  type AppearanceProfile,
  type FrameFeatures,
  type PreferenceEvent,
  type Recommendation,
  type ScoredCandidate,
} from "./recommend.ts";

/** Structured, visual-only view of the chat/voice constraints that shape the Mirror slate. */
export type SlateFilters = {
  active: boolean;
  shapes: string[];
  colors: string[];
  materials: string[];
  rims: string[];
  categories: string[];
  sizes: string[];
  genders: string[];
  maxPriceRupees: number | null;
};

export const EMPTY_FILTERS: SlateFilters = {
  active: false,
  shapes: [],
  colors: [],
  materials: [],
  rims: [],
  categories: [],
  sizes: [],
  genders: [],
  maxPriceRupees: null,
};

const SHAPE_CANON: Record<string, string> = {
  round: "round",
  circle: "round",
  circular: "round",
  gol: "round",
  rectangle: "rectangle",
  rectangular: "rectangle",
  rect: "rectangle",
  wayfarer: "rectangle",
  square: "square",
  chaukor: "square",
  "cat eye": "cat-eye",
  "cat-eye": "cat-eye",
  cateye: "cat-eye",
  aviator: "aviator",
  clubmaster: "clubmaster",
  browline: "clubmaster",
  geometric: "geometric",
  hexagon: "geometric",
  hexagonal: "geometric",
  wrap: "geometric",
  oval: "oval",
};

function canonShape(raw: string): string {
  const key = raw.trim().toLowerCase().replace(/\s+/g, " ");
  return SHAPE_CANON[key] ?? key.replace(/\s+/g, "-");
}

const COLOR_RULES: [RegExp, string][] = [
  [/tortoise/, "tortoise"],
  [/brown|demi/, "brown"],
  [/black/, "black"],
  [/blue/, "blue"],
  [/transparent|crystal|clear/, "transparent"],
  [/gunmetal/, "gunmetal"],
  [/gold/, "gold"],
  [/silver/, "silver"],
  [/gr[ae]y/, "grey"],
  [/red/, "red"],
  [/green/, "green"],
  [/pink|^rose$/, "pink"],
  [/white/, "white"],
  [/purple|violet/, "purple"],
  [/orange|blaze/, "orange"],
  [/yellow/, "yellow"],
  [/copper/, "copper"],
];

export function colorFamilies(color: string): string[] {
  const s = (color ?? "").trim().toLowerCase();
  if (!s) return [];
  const out: string[] = [];
  for (const [re, family] of COLOR_RULES) {
    if (re.test(s) && !out.includes(family)) out.push(family);
  }
  return out;
}

function canonColor(raw: string): string {
  const families = colorFamilies(raw);
  if (families.length) return families[0];
  return raw.trim().toLowerCase();
}

function canonRim(raw: string): string {
  const s = raw.trim().toLowerCase();
  if (s.includes("rimless") || s === "none") return "rimless";
  if (s.includes("half") || s.includes("semi")) return "half rim";
  if (s.includes("full")) return "full rim";
  return s;
}

function useCaseCategory(raw: string): string | null {
  const s = raw.trim().toLowerCase();
  if (/(sun|sport|drive|beach|outdoor|travel|trek|run|cycle)/.test(s)) return "sunglasses";
  if (/(computer|screen|reading|office|laptop|gaming|study)/.test(s)) return "eyeglasses";
  return null;
}

function listValue(value: unknown): string[] {
  if (value === null || value === undefined || value === false || value === "") return [];
  if (Array.isArray(value)) return value.flatMap((v) => listValue(v));
  return String(value)
    .split(/[,;|]/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function uniq(values: string[]): string[] {
  return Array.from(new Set(values.filter(Boolean)));
}

function constraintKey(c: { key?: string; text?: string; label?: string }): string {
  if (typeof c.key === "string" && c.key) return c.key.toLowerCase();
  const text = typeof c.text === "string" ? c.text : "";
  const m = text.match(/^([^:]+):/);
  if (m) return m[1].trim().toLowerCase().replace(/\s+/g, "_");
  const label = typeof c.label === "string" ? c.label : "";
  return label.trim().toLowerCase().replace(/\s+/g, "_");
}

/**
 * Compile the authoritative chat/voice constraint state into visual filters.
 * Non-visual session state (selected_sku, rx, pincode, delivery deadlines, …) is
 * deliberately ignored so it can never reshuffle the Mirror slate.
 */
export function compileSlateFilters(raw: unknown): SlateFilters {
  const out: SlateFilters = {
    ...EMPTY_FILTERS,
    shapes: [],
    colors: [],
    materials: [],
    rims: [],
    categories: [],
    sizes: [],
    genders: [],
  };
  type ConstraintEntry = { key?: string; value?: unknown; text?: string; label?: string };
  const entries: ConstraintEntry[] = Array.isArray(raw)
    ? (raw as ConstraintEntry[])
    : raw && typeof raw === "object"
      ? Object.entries(raw as Record<string, unknown>).map(([key, value]) => ({ key, value }))
      : [];
  for (const entry of entries) {
    const key = constraintKey(entry);
    const values = listValue(entry.value ?? entry.text);
    if (!values.length) continue;
    switch (key) {
      case "shapes":
      case "shape":
        out.shapes.push(...values.map(canonShape));
        break;
      case "colors":
      case "color":
      case "colour":
        out.colors.push(...values.map(canonColor));
        break;
      case "material":
      case "materials":
        out.materials.push(...values.map((v) => v.trim().toLowerCase()));
        break;
      case "frame_type":
      case "rim":
      case "rim_type":
        out.rims.push(...values.map(canonRim));
        break;
      case "use_case":
      case "occasion":
        out.categories.push(...values.map(useCaseCategory).filter((v): v is string => !!v));
        break;
      case "category":
        out.categories.push(...values.map((v) => v.trim().toLowerCase()));
        break;
      case "frame_size":
      case "size":
        out.sizes.push(...values.map((v) => v.trim().toLowerCase()));
        break;
      case "gender":
        out.genders.push(...values.map((v) => v.trim().toLowerCase()));
        break;
      case "budget_paise": {
        const n = Number(values[0]);
        if (Number.isFinite(n) && n > 0) out.maxPriceRupees = n / 100;
        break;
      }
      default:
        break;
    }
  }
  out.shapes = uniq(out.shapes);
  out.colors = uniq(out.colors);
  out.materials = uniq(out.materials);
  out.rims = uniq(out.rims);
  out.categories = uniq(out.categories);
  out.sizes = uniq(out.sizes);
  out.genders = uniq(out.genders);
  out.active = !!(
    out.shapes.length ||
    out.colors.length ||
    out.materials.length ||
    out.rims.length ||
    out.categories.length ||
    out.sizes.length ||
    out.genders.length ||
    out.maxPriceRupees !== null
  );
  return out;
}

export function filtersKey(f: SlateFilters): string {
  if (!f.active) return "";
  return JSON.stringify({
    shapes: f.shapes,
    colors: f.colors,
    materials: f.materials,
    rims: f.rims,
    categories: f.categories,
    sizes: f.sizes,
    genders: f.genders,
    maxPrice: f.maxPriceRupees,
  });
}

export function picksKey(picks: { sku_id?: string }[] | undefined): string {
  if (!picks || !picks.length) return "";
  return picks.map((p) => p.sku_id ?? "").filter(Boolean).join("|");
}

function materialMatches(item: CatalogItem, f: FrameFeatures, want: string): boolean {
  const itemMat = `${item.material ?? ""} ${item.materialFamily ?? ""}`.toLowerCase();
  if (want === "non-metal" || want === "non metal") return !f.metal;
  if (want === "metal" || want === "wire" || want === "stainless steel" || want === "titanium") {
    return f.metal;
  }
  if (want === "tr90") return itemMat.includes("tr90");
  if (want === "ultem") return itemMat.includes("ultem");
  if (want === "polycarbonate") return itemMat.includes("polycarbonate");
  return itemMat.includes(want) || f.material === want;
}

type DimCheck = { total: number; matched: number };

function checkFilters(c: ScoredCandidate, filters: SlateFilters): DimCheck {
  const { item, features: f } = c;
  let total = 0;
  let matched = 0;
  const dim = (ok: boolean) => {
    total += 1;
    if (ok) matched += 1;
  };
  if (filters.shapes.length) dim(filters.shapes.includes(f.shape));
  if (filters.colors.length) {
    const fams = colorFamilies(item.color);
    dim(filters.colors.some((col) => fams.includes(col) || (item.color ?? "").toLowerCase().includes(col)));
  }
  if (filters.materials.length) dim(filters.materials.some((m) => materialMatches(item, f, m)));
  if (filters.rims.length) dim(filters.rims.includes((item.rimType ?? f.rim).toLowerCase()));
  if (filters.categories.length) dim(filters.categories.includes((item.category ?? f.category).toLowerCase()));
  if (filters.sizes.length) dim(filters.sizes.includes((item.frameSize ?? "").toLowerCase()));
  if (filters.genders.length) {
    const g = (item.gender ?? "").toLowerCase();
    dim(g === "unisex" || filters.genders.some((want) => want === g));
  }
  if (filters.maxPriceRupees !== null) {
    dim(typeof item.price === "number" ? item.price <= filters.maxPriceRupees : true);
  }
  return { total, matched };
}

function filterLabel(filters: SlateFilters): string {
  const bits: string[] = [];
  if (filters.shapes.length) bits.push(filters.shapes.join("/"));
  if (filters.colors.length) bits.push(filters.colors.join("/"));
  if (filters.materials.length) bits.push(filters.materials.join("/"));
  if (filters.rims.length) bits.push(filters.rims.join("/"));
  if (filters.categories.length) bits.push(filters.categories.join("/"));
  if (filters.sizes.length) bits.push(`${filters.sizes.join("/")} size`);
  if (filters.genders.length) bits.push(filters.genders.join("/"));
  if (filters.maxPriceRupees !== null) bits.push(`under ₹${Math.round(filters.maxPriceRupees)}`);
  return bits.join(" · ");
}

const AFF_SHAPES = ["rectangle", "square", "cat-eye", "round", "geometric", "aviator", "clubmaster", "oval"];
const AFF_RIMS = ["Rimless", "Half Rim", "Full Rim"];
const AFF_MATERIALS = ["acetate", "metal", "mixed", "plastic"];
const AFF_BOLD = ["light", "medium", "bold"];
const AFF_COLORS = [
  "black",
  "brown",
  "tortoise",
  "blue",
  "red",
  "silver",
  "gold",
  "gunmetal",
  "grey",
  "transparent",
  "pink",
  "purple",
  "green",
  "yellow",
  "white",
  "orange",
  "copper",
];

const AFF_DIM =
  AFF_SHAPES.length +
  AFF_COLORS.length +
  AFF_RIMS.length +
  AFF_MATERIALS.length +
  AFF_BOLD.length +
  2 +
  3;

function affinityVector(c: ScoredCandidate): number[] {
  const f = c.features;
  const v = new Array<number>(AFF_DIM).fill(0);
  let o = 0;
  const put = (list: string[], value: string, w: number) => {
    const idx = list.indexOf(value);
    if (idx >= 0) v[o + idx] = Math.max(v[o + idx], w);
  };
  put(AFF_SHAPES, f.shape, 0.95);
  o += AFF_SHAPES.length;
  for (const fam of colorFamilies(c.item.color)) put(AFF_COLORS, fam, 0.7);
  o += AFF_COLORS.length;
  put(AFF_RIMS, f.rim, 0.35);
  o += AFF_RIMS.length;
  put(AFF_MATERIALS, f.material, 0.35);
  o += AFF_MATERIALS.length;
  put(AFF_BOLD, f.boldClass, 0.3);
  o += AFF_BOLD.length;
  v[o + (f.category === "Sunglasses" ? 1 : 0)] = 0.35;
  o += 2;
  // CIELAB chroma coordinates, scaled to the same order as the categorical blocks.
  v[o] = clamp((f.lab.L - 50) / 50, -1, 1) * 0.3;
  v[o + 1] = clamp(f.lab.a / 40, -1, 1) * 0.3;
  v[o + 2] = clamp(f.lab.b / 50, -1, 1) * 0.3;
  return v;
}

export type SlateOptions = {
  items: CatalogItem[];
  profile: AppearanceProfile;
  liked?: string[];
  events?: PreferenceEvent[];
  filters?: SlateFilters;
  dnaPicks?: DnaPick[];
  limit?: number;
  pinnedId?: string | null;
};

export type SlateBasis = "constraint" | "picks" | "liked" | "profile";

export type SlateResult = {
  recs: Recommendation[];
  filters: SlateFilters;
  /** true when every returned frame satisfies the active visual filters */
  strict: boolean;
  basis: SlateBasis;
};

const RRF_K = 60;
const W_BASE = 1.0;
const W_AFFINITY = 1.35;
const W_DNA = 1.5;
const W_SOFT = 0.9;
// Retrieval channels contribute their top-K; beyond that a rank says nothing useful.
const TOP_K = 120;

function rrf(rank: number): number {
  return rank >= 0 ? 1 / (RRF_K + rank) : 0;
}

/**
 * Hybrid, deterministic recommendation slate.
 *
 * Channels: appearance fit (profile), preference affinity from liked frames and
 * implicit events (EMA centroid in attribute + colour space), explicit chat/voice
 * constraint filters, and conversational retrieval picks. Channels are fused with
 * Reciprocal Rank Fusion, availability is applied last, and Maximal Marginal
 * Relevance diversifies the top list. The result depends only on its inputs — never
 * on which frame is currently selected — so selection can never reshuffle the slate.
 */
export function rankSlate(opts: SlateOptions): SlateResult {
  const limit = Math.max(1, opts.limit ?? 10);
  const filters = opts.filters ?? EMPTY_FILTERS;
  const scored = scoreCandidates(opts.items, opts.profile);
  if (!scored.length) {
    return { recs: [], filters, strict: false, basis: "profile" };
  }
  const byId = new Map<string, ScoredCandidate>();
  const baseRank = new Map<string, number>();
  scored.forEach((c, i) => {
    byId.set(c.id, c);
    baseRank.set(c.id, i);
  });

  // --- Channel: preference affinity (likes are strong, implicit events weak) ---
  const weights = new Map<string, number>();
  for (const id of opts.liked ?? []) {
    if (byId.has(id)) weights.set(id, Math.max(weights.get(id) ?? 0, 1));
  }
  for (const ev of opts.events ?? []) {
    if (!ev || !byId.has(ev.itemId)) continue;
    const w = 0.35 * (ev.weight ?? 1);
    if (w <= 0) continue;
    weights.set(ev.itemId, Math.max(weights.get(ev.itemId) ?? 0, w));
  }
  let affRank = new Map<string, number>();
  let affScore = new Map<string, number>();
  if (weights.size > 0) {
    const centroid = new Array<number>(AFF_DIM).fill(0);
    for (const [id, w] of weights) {
      const c = byId.get(id)!;
      const vec = affinityVector(c);
      for (let i = 0; i < AFF_DIM; i++) centroid[i] += vec[i] * w;
    }
    const affs = scored
      .map((c) => ({ id: c.id, s: Math.max(0, cosine(affinityVector(c), centroid)) }))
      .sort((a, b) => b.s - a.s || a.id.localeCompare(b.id));
    affs.forEach((a, i) => {
      affRank.set(a.id, i);
      affScore.set(a.id, a.s);
    });
  }

  // --- Channel: conversational retrieval picks (chat / voice) ---
  const dnaRank = new Map<string, number>();
  const dnaExplanation = new Map<string, string>();
  (opts.dnaPicks ?? []).forEach((p, i) => {
    if (!p?.sku_id || !byId.has(p.sku_id) || dnaRank.has(p.sku_id)) return;
    dnaRank.set(p.sku_id, dnaRank.size);
    if (p.explanation) dnaExplanation.set(p.sku_id, p.explanation);
  });

  // --- Explicit visual constraints: hard gate when satisfiable, partial match otherwise ---
  let pool = scored;
  let strict = false;
  if (filters.active) {
    const matches = scored.filter((c) => {
      const chk = checkFilters(c, filters);
      return chk.total > 0 && chk.matched === chk.total;
    });
    if (matches.length > 0) {
      pool = matches;
      strict = true;
    }
  }

  const fused = pool.map((c) => {
    const br = baseRank.get(c.id);
    const ar = affRank.get(c.id);
    let s = br !== undefined && br < TOP_K ? W_BASE * rrf(br) : 0;
    s += ar !== undefined && ar < TOP_K ? W_AFFINITY * rrf(ar) : 0;
    s += W_DNA * rrf(dnaRank.get(c.id) ?? -1);
    if (filters.active && !strict) {
      const chk = checkFilters(c, filters);
      s += W_SOFT * (chk.total ? chk.matched / chk.total : 0) * rrf(0);
    }
    return { c, fused: s };
  });
  fused.sort(
    (a, b) =>
      b.fused - a.fused ||
      (baseRank.get(a.c.id) ?? 0) - (baseRank.get(b.c.id) ?? 0) ||
      a.c.id.localeCompare(b.c.id)
  );
  const minF = fused[fused.length - 1]?.fused ?? 0;
  const maxF = fused[0]?.fused ?? 0;
  const spanF = Math.max(1e-9, maxF - minF);
  const rel = (s: number) => (s - minF) / spanF;

  // Business boost applied last: availability.
  const boosted = fused.map((x) => {
    const available = x.c.item.inStock !== false;
    const boost = available ? 1 : 0.85;
    return { ...x, rel: rel(x.fused) * boost, boost };
  });
  boosted.sort(
    (a, b) =>
      b.rel - a.rel ||
      (baseRank.get(a.c.id) ?? 0) - (baseRank.get(b.c.id) ?? 0) ||
      a.c.id.localeCompare(b.c.id)
  );

  // Conversational retrieval picks lead the slate in their retrieval order (in-stock
  // first). They were diversified upstream, so MMR does not reorder them; explicit
  // visual filters have already narrowed the pool above.
  const chosen: typeof boosted = [];
  const used = new Set<string>();
  const picksInPool = boosted
    .filter((x) => dnaRank.has(x.c.id))
    .sort(
      (a, b) =>
        b.boost - a.boost ||
        (dnaRank.get(a.c.id) ?? 0) - (dnaRank.get(b.c.id) ?? 0) ||
        a.c.id.localeCompare(b.c.id)
    );
  for (const p of picksInPool) {
    if (chosen.length >= limit) break;
    chosen.push(p);
    used.add(p.c.id);
  }

  // Maximal Marginal Relevance fills the rest for visual diversity.
  const lambda = 0.8;
  while (chosen.length < Math.min(limit, boosted.length)) {
    let best: (typeof boosted)[number] | null = null;
    let bestScore = -Infinity;
    for (const cand of boosted) {
      if (used.has(cand.c.id)) continue;
      let maxSim = 0;
      for (const pick of chosen) maxSim = Math.max(maxSim, cosine(cand.c.vec, pick.c.vec));
      const mmr = lambda * cand.rel - (1 - lambda) * maxSim;
      if (
        mmr > bestScore + 1e-9 ||
        (Math.abs(mmr - bestScore) <= 1e-9 &&
          best &&
          cand.rel > best.rel)
      ) {
        bestScore = mmr;
        best = cand;
      }
    }
    if (!best) break;
    chosen.push(best);
    used.add(best.c.id);
  }

  // Optional pin (kept in natural position; appended only if absent from the selection).
  const pinnedId = opts.pinnedId ?? null;
  let pinnedAppended = false;
  if (pinnedId && !used.has(pinnedId) && byId.has(pinnedId)) {
    const bay = byId.get(pinnedId)!;
    const pinOk = !filters.active || strict || checkFilters(bay, filters).matched > 0;
    if (pinOk) {
      const base = boosted.find((x) => x.c.id === pinnedId);
      if (base) {
        chosen.push(base);
        pinnedAppended = true;
      }
    }
  }

  const hasConstraint = filters.active && strict;
  const hasDna = dnaRank.size > 0 && chosen.some((x) => dnaRank.has(x.c.id));
  const hasLiked = weights.size > 0;
  const basis: SlateBasis = hasConstraint ? "constraint" : hasDna ? "picks" : hasLiked ? "liked" : "profile";
  const label = filterLabel(filters);

  const recs: Recommendation[] = chosen.map((x) => {
    const c = x.c;
    const reasons: string[] = [];
    if (hasConstraint) reasons.push(`${label} — as you asked`);
    else if (filters.active) reasons.push(`Closest match to ${label}`);
    const dnaWhy = dnaExplanation.get(c.id);
    if (dnaWhy) reasons.push(dnaWhy);
    if (hasLiked && (affScore.get(c.id) ?? 0) > 0.45) reasons.push("Similar to a frame you liked");
    reasons.push(`Fits your ${opts.profile.faceShape} face`);
    reasons.push(`Flatters your ${opts.profile.skin.undertone} undertone`);
    const matchPct = Math.round(clamp(62 + 36 * x.rel, 62, 98) * x.boost);
    return {
      item: c.item,
      itemIndex: c.itemIndex,
      id: c.id,
      score: x.rel,
      matchPct,
      breakdown: c.breakdown,
      reasons: reasons.slice(0, 3),
      pinned: pinnedAppended && c.id === pinnedId,
    };
  });

  return { recs, filters, strict, basis };
}

export type SelectionCause = "initial" | "tune" | "profile" | "explicit";

/**
 * Decide which frame stays selected after a new slate arrives.
 * Selecting a frame is never a reason to re-rank or re-select; only an explicit
 * chat/voice request moves the selection to the new top pick.
 */
export function nextSelectedSku(
  prev: string | null,
  recs: Recommendation[],
  cause: SelectionCause
): string | null {
  if (!recs.length) return null;
  if (cause === "explicit") return recs[0].id;
  if (prev && recs.some((r) => r.id === prev)) return prev;
  return recs[0].id;
}
