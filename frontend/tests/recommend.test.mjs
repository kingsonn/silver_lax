import test from "node:test";
import assert from "node:assert/strict";
import {
  classifyFaceShape,
  describePalette,
  describeSceneColor,
  describeSkin,
  rankFrames,
} from "../src/tryon/recommend.ts";

function profileFor(overrides = {}) {
  const skin = overrides.skin ?? describeSkin([184, 132, 99], 0.9);
  const hair = overrides.hair === undefined ? describeSceneColor([34, 27, 24], 0.85) : overrides.hair;
  const outfit =
    overrides.outfit === undefined ? describeSceneColor([35, 52, 88], 0.8, "navy") : overrides.outfit;
  const palette = describePalette(skin, hair, outfit);
  const faceShape = overrides.faceShape ?? "oval";
  const faceWidthMm = overrides.faceWidthMm ?? 138;
  return {
    faceShape,
    shapeConfidence: 0.82,
    ratios: {
      lengthWidth: faceShape === "round" ? 1.24 : faceShape === "oblong" ? 1.62 : 1.4,
      jawCheek: faceShape === "round" ? 0.86 : faceShape === "square" ? 0.9 : 0.78,
      foreheadCheek: faceShape === "heart" ? 0.94 : 0.86,
    },
    faceWidthMm,
    faceLengthMm: faceWidthMm * 1.4,
    skin,
    hair,
    outfit,
    palette,
    traits: [],
    observedAt: 0,
  };
}

function frame(overrides = {}) {
  return {
    id: "test-frame",
    code: "TEST",
    name: "Test Frame",
    shape: "rectangle",
    color: "Black",
    colorHex: "#19191c",
    templeHex: "#19191c",
    rimType: "Full Rim",
    materialFamily: "Acetate",
    category: "Eyeglasses",
    frameWidthMm: 140,
    lensWidthMm: 50,
    lensHeightMm: 40,
    inStock: true,
    swatchCount: 4,
    productUrl: "https://example.test/frame",
    image: "/frames/test.png",
    price: 1999,
    ...overrides,
  };
}

function catalogFixture(count = 757) {
  const shapes = ["rectangle", "round", "square", "aviator", "cat-eye", "wayfarer", "geometric", "oval", "browline"];
  const colours = [
    ["Black", "#19191c"],
    ["Tortoise", "#6b452a"],
    ["Blue", "#284b82"],
    ["Gold", "#c8a24a"],
    ["Silver", "#b8bcc4"],
    ["Transparent", "#e6e8ec"],
    ["Brown", "#4a3324"],
    ["Pink", "#d98c9a"],
  ];
  const rims = ["Full Rim", "Half Rim", "Rimless"];
  const materials = ["Acetate", "Metal", "TR90", "Titanium"];
  const frames = [];
  for (let i = 0; i < count; i++) {
    const [color, hex] = colours[(i * 3 + Math.floor(i / shapes.length)) % colours.length];
    frames.push(
      frame({
        id: `sku-${i}`,
        code: `SKU${i}`,
        name: `Frame ${i}`,
        shape: shapes[i % shapes.length],
        color,
        colorHex: hex,
        templeHex: hex,
        rimType: rims[i % rims.length],
        materialFamily: materials[i % materials.length],
        frameWidthMm: 128 + (i % 29),
        lensWidthMm: 46 + (i % 11),
        lensHeightMm: 34 + (i % 12),
        inStock: i % 7 !== 0,
        price: 500 + (i % 12) * 400,
        swatchCount: 1 + (i % 5),
        image: `/frames/sku-${i}.png`,
      })
    );
  }
  return frames;
}

const catalog = catalogFixture();

// Fixture with full shape x colour / material / rim coverage for the hybrid-slate tests.
function slateCatalogFixture(count = 757) {
  const shapes = ["rectangle", "round", "square", "aviator", "cat-eye", "geometric", "oval", "clubmaster"];
  const colours = [
    ["Black", "#19191c"],
    ["Tortoise", "#6b452a"],
    ["Blue", "#284b82"],
    ["Gold", "#c8a24a"],
    ["Silver", "#b8bcc4"],
    ["Transparent", "#e6e8ec"],
    ["Brown", "#4a3324"],
    ["Pink", "#d98c9a"],
  ];
  const rims = ["Full Rim", "Half Rim", "Rimless"];
  const materials = ["Acetate", "Metal", "TR90", "Titanium"];
  const sizes = ["Narrow", "Medium", "Wide"];
  const genders = ["Men", "Women", "Unisex"];
  const frames = [];
  for (let i = 0; i < count; i++) {
    const [color, hex] = colours[(i + Math.floor(i / shapes.length)) % colours.length];
    frames.push(
      frame({
        id: `sku-${i}`,
        code: `SKU${i}`,
        name: `Frame ${i}`,
        shape: shapes[i % shapes.length],
        color,
        colorHex: hex,
        templeHex: hex,
        rimType: rims[Math.floor(i / shapes.length) % rims.length],
        materialFamily: materials[Math.floor(i / (shapes.length * 2)) % materials.length],
        frameSize: sizes[Math.floor(i / 5) % sizes.length],
        gender: genders[Math.floor(i / 7) % genders.length],
        frameWidthMm: 128 + (i % 29),
        lensWidthMm: 46 + (i % 11),
        lensHeightMm: 34 + (i % 12),
        inStock: i % 7 !== 0,
        price: 500 + (i % 12) * 400,
        swatchCount: 1 + (i % 5),
        image: `/frames/sku-${i}.png`,
      })
    );
  }
  return frames;
}

const slateCatalog = slateCatalogFixture();

test("CIELAB skin descriptors separate depth and undertone", () => {
  const warmMedium = describeSkin([184, 132, 99], 0.9);
  const deep = describeSkin([104, 69, 52], 0.9);
  const cool = describeSkin([208, 158, 158], 0.9);
  assert.equal(warmMedium.undertone, "warm");
  assert.ok(["medium", "tan"].includes(warmMedium.depth));
  assert.ok(deep.depth === "deep" || deep.depth === "rich");
  assert.ok(deep.ita < warmMedium.ita);
  assert.equal(cool.undertone, "cool");
});

test("face-shape classifier handles the seven archetypes from landmark ratios", () => {
  assert.equal(classifyFaceShape({ lengthWidth: 1.23, jawCheek: 0.86, foreheadCheek: 0.86 }).shape, "round");
  assert.equal(classifyFaceShape({ lengthWidth: 1.66, jawCheek: 0.78, foreheadCheek: 0.85 }).shape, "oblong");
  assert.equal(classifyFaceShape({ lengthWidth: 1.31, jawCheek: 0.9, foreheadCheek: 0.88 }).shape, "square");
  assert.equal(classifyFaceShape({ lengthWidth: 1.4, jawCheek: 0.68, foreheadCheek: 0.94 }).shape, "heart");
  assert.equal(classifyFaceShape({ lengthWidth: 1.38, jawCheek: 0.68, foreheadCheek: 0.76 }).shape, "diamond");
  assert.equal(classifyFaceShape({ lengthWidth: 1.3, jawCheek: 0.9, foreheadCheek: 0.76 }).shape, "triangle");
  assert.equal(classifyFaceShape({ lengthWidth: 1.42, jawCheek: 0.81, foreheadCheek: 0.88 }).shape, "oval");
});

test("round faces prefer angular frames over round frames", () => {
  const profile = profileFor({ faceShape: "round" });
  const items = [
    frame({ id: "round", name: "Round", shape: "round" }),
    frame({ id: "rect", name: "Rectangle", shape: "rectangle" }),
  ];
  const recs = rankFrames(items, profile, { limit: 2 });
  assert.equal(recs[0].id, "rect");
  assert.ok(recs[0].breakdown.fitShape > recs[1].breakdown.fitShape);
});

test("frame width is fitted to the measured face width", () => {
  const profile = profileFor({ faceWidthMm: 150 });
  const items = [
    frame({ id: "narrow", name: "Narrow", frameWidthMm: 132 }),
    frame({ id: "wide", name: "Wide", frameWidthMm: 154 }),
  ];
  const recs = rankFrames(items, profile, { limit: 2 });
  assert.equal(recs[0].id, "wide");
  assert.ok(recs[0].breakdown.fitSize > recs[1].breakdown.fitSize);
});

test("warm skin and warm hair favour tortoise over cool blue", () => {
  const profile = profileFor();
  const items = [
    frame({ id: "blue", color: "Blue", colorHex: "#284b82", templeHex: "#284b82" }),
    frame({ id: "tortoise", color: "Tortoise", colorHex: "#6b452a", templeHex: "#6b452a" }),
  ];
  const recs = rankFrames(items, profile, { limit: 2 });
  assert.equal(recs[0].id, "tortoise");
  assert.ok(recs[0].breakdown.harmony > recs[1].breakdown.harmony);
});

test("out-of-stock frames do not outrank in-stock alternatives", () => {
  const profile = profileFor();
  const items = [
    frame({ id: "sold-out", inStock: false }),
    frame({ id: "available", inStock: true }),
  ];
  const recs = rankFrames(items, profile, { limit: 2 });
  assert.equal(recs[0].id, "available");
});

test("preference events lift the styles the user keeps choosing", () => {
  const profile = profileFor({ faceShape: "oval" });
  const items = [];
  for (let i = 0; i < 6; i++) {
    items.push(frame({ id: `round-${i}`, shape: "round", name: `Round ${i}`, frameWidthMm: 138 + i }));
    items.push(frame({ id: `rect-${i}`, shape: "rectangle", name: `Rect ${i}`, frameWidthMm: 138 + i }));
  }
  const base = new Map(rankFrames(items, profile, { limit: 12 }).map((r) => [r.id, r.score]));
  const tapped = ["round-0", "round-1", "round-2"].map((itemId) => ({ itemId, weight: 1 }));
  const tuned = rankFrames(items, profile, { limit: 12, events: tapped });
  const tunedRound = tuned.find((r) => r.id === "round-4");
  assert.ok(tunedRound.breakdown.preference > 0.5);
  assert.ok(tunedRound.score > base.get("round-4"));
  assert.ok(tuned[0].id.startsWith("round-"));
  assert.ok(tuned[0].reasons.some((reason) => /choos|prefer|lean/.test(reason)));
});

test("top ten from the 757-frame catalogue are unique, diverse and grounded in fit", () => {
  const profile = profileFor({ faceShape: "round", faceWidthMm: 138 });
  const recs = rankFrames(catalog, profile, { limit: 10 });
  assert.equal(recs.length, 10);
  assert.equal(new Set(recs.map((r) => r.id)).size, 10);
  assert.ok(recs.every((r) => r.matchPct >= 55 && r.matchPct <= 98));
  assert.ok(recs.every((r) => r.reasons.length >= 1 && r.reasons.length <= 3));
  assert.notEqual(recs[0].item.shape, "round");
  assert.ok(Math.abs(recs[0].item.frameWidthMm - 141) <= 8);
  const shapes = new Set(recs.map((r) => r.item.shape));
  const colours = new Set(recs.map((r) => r.item.color));
  assert.ok(shapes.size >= 4, `expected at least 4 shapes, got ${shapes.size}`);
  assert.ok(colours.size >= 4, `expected at least 4 colours, got ${colours.size}`);
});

test("a manually selected frame stays in the ten picks", () => {
  const profile = profileFor({ faceShape: "round" });
  const base = rankFrames(catalog, profile, { limit: 10 });
  const pinnedItem = catalog.find((f) => !base.some((r) => r.id === f.id));
  const recs = rankFrames(catalog, profile, { limit: 10, pinnedId: pinnedItem.id });
  assert.equal(recs.length, 10);
  const pinned = recs.find((r) => r.id === pinnedItem.id);
  assert.ok(pinned);
  assert.equal(pinned.pinned, true);
});

// --- Hybrid slate engine, stability and chat/voice sync (added with the session recommender) ---
import {
  compileSlateFilters,
  colorFamilies,
  filtersKey,
  nextSelectedSku,
  rankSlate,
} from "../src/tryon/slate.ts";
import { decideMirrorSync, initialMirrorSync } from "../src/chat/pickSync.ts";

const ids = (recs) => recs.map((r) => r.id);

test("chat/voice constraints compile to visual filters and ignore non-visual session state", () => {
  const f = compileSlateFilters([
    { key: "shapes", value: ["Round"] },
    { key: "colors", value: "Blue, Transparent" },
    { key: "selected_sku", value: "sku-3" },
    { key: "pincode", value: "560001" },
    { key: "deadline_iso", value: "2026-12-25" },
    { key: "budget_paise", value: "150000" },
  ]);
  assert.deepEqual(f.shapes, ["round"]);
  assert.deepEqual(f.colors, ["blue", "transparent"]);
  assert.equal(f.maxPriceRupees, 1500);
  assert.equal(f.active, true);
  const same = compileSlateFilters([
    { key: "shapes", value: ["Round"] },
    { key: "colors", value: "Blue, Transparent" },
    { key: "budget_paise", value: "150000" },
  ]);
  assert.equal(filtersKey(f), filtersKey(same));
  assert.equal(filtersKey(compileSlateFilters([{ key: "selected_sku", value: "sku-1" }])), "");
  assert.ok(colorFamilies("Brown Demi").includes("brown"));
  assert.ok(colorFamilies("Shiny Transparent Pink").includes("transparent"));
});

test("explicit chat/voice filters shape the Mirror slate strictly", () => {
  const profile = profileFor({ faceShape: "oval" });
  const filters = compileSlateFilters([
    { key: "shapes", value: ["Round"] },
    { key: "colors", value: ["Blue"] },
  ]);
  const slate = rankSlate({ items: slateCatalog, profile, filters, limit: 10 });
  assert.equal(slate.strict, true);
  assert.equal(slate.basis, "constraint");
  assert.equal(slate.recs.length, 10);
  assert.ok(slate.recs.every((r) => r.item.shape === "round"));
  assert.ok(slate.recs.every((r) => colorFamilies(r.item.color).includes("blue")));
  assert.ok(slate.recs.every((r) => /as you asked/.test(r.reasons[0])));

  // Removing the filter restores the base order unchanged.
  const base = rankSlate({ items: slateCatalog, profile, filters: compileSlateFilters([]), limit: 10 }).recs;
  const restored = rankSlate({ items: slateCatalog, profile, filters: compileSlateFilters([]), limit: 10 }).recs;
  assert.deepEqual(ids(restored), ids(base));

  // An unsatisfiable filter falls back to the closest matches and says so.
  const impossible = compileSlateFilters([
    { key: "shapes", value: ["Aviator"] },
    { key: "colors", value: ["Purple"] },
  ]);
  const soft = rankSlate({ items: slateCatalog, profile, filters: impossible, limit: 10 });
  assert.equal(soft.strict, false);
  assert.equal(soft.recs.length, 10);
  assert.ok(soft.recs[0].reasons[0].startsWith("Closest match"));
});

test("selection never reshuffles the slate and survives like-tuning", () => {
  const profile = profileFor({ faceShape: "round", faceWidthMm: 138 });
  const liked = slateCatalog.filter((f) => f.shape === "round" && f.color === "Blue").slice(0, 2).map((f) => f.id);
  assert.equal(liked.length, 2);
  const opts = { items: slateCatalog, profile, liked, limit: 10 };
  const first = rankSlate(opts);
  assert.equal(first.recs.length, 10);
  // Determinism: the same inputs always yield the same ordered slate.
  assert.deepEqual(ids(rankSlate(opts).recs), ids(first.recs));
  // Selecting any frame in the slate (passed as pinnedId) must not reorder or replace anything.
  for (const id of ids(first.recs)) {
    assert.deepEqual(ids(rankSlate({ ...opts, pinnedId: id }).recs), ids(first.recs));
  }
  // Likes tune the slate deterministically: similar frames rise and explain themselves.
  assert.ok(first.recs.some((r) => r.reasons.some((why) => /liked/.test(why))));
  const roundBlueHit = first.recs.filter((r) => r.item.shape === "round").length;
  assert.ok(roundBlueHit >= 3, `expected round frames lifted by likes, got ${roundBlueHit}`);
  // Tuning keeps the worn frame selected; only an explicit request moves selection.
  const prev = first.recs[4].id;
  assert.equal(nextSelectedSku(prev, first.recs, "tune"), prev);
  assert.equal(nextSelectedSku(prev, first.recs, "profile"), prev);
  assert.equal(nextSelectedSku(prev, first.recs, "explicit"), first.recs[0].id);
  assert.equal(nextSelectedSku("not-in-slate", first.recs, "tune"), first.recs[0].id);
});

test("conversational picks lead the blended slate without overruling explicit filters", () => {
  const profile = profileFor({ faceShape: "oval" });
  const picks = ["sku-10", "sku-11", "sku-12"].map((sku_id) => ({ sku_id, match_pct: 85, explanation: "FrameDNA match" }));
  const slate = rankSlate({ items: slateCatalog, profile, dnaPicks: picks, limit: 10 });
  assert.equal(slate.recs[0].id, "sku-10");
  assert.equal(slate.basis, "picks");
  assert.ok(slate.recs[0].reasons.includes("FrameDNA match"));
  // A pick excluded by an explicit colour filter cannot leak into the slate.
  const blue = compileSlateFilters([{ key: "colors", value: ["Blue"] }]);
  const filtered = rankSlate({ items: slateCatalog, profile, dnaPicks: picks, filters: blue, limit: 10 });
  assert.equal(filtered.strict, true);
  assert.ok(filtered.recs.every((r) => colorFamilies(r.item.color).includes("blue")));
});

test("chat/voice sync only changes Mirror picks on a real recommendation request", () => {
  const session = [{ key: "selected_sku", value: "sku-3" }];
  let state = initialMirrorSync([], []);
  // Ordering / delivery cards never hijack picks or selection, even if they carry skus.
  const delivery = decideMirrorSync(state, {
    type: "reply",
    cardType: "delivery",
    topSkus: ["sku-9"],
    activeConstraints: session,
  });
  assert.equal(delivery.adoptPicks, false);
  assert.equal(delivery.explicitChange, false);
  state = delivery.state;
  // A recommendation reply with new picks is adopted.
  const reco = decideMirrorSync(state, {
    type: "reply",
    cardType: "explore",
    topSkus: ["sku-4", "sku-5"],
    activeConstraints: session,
  });
  assert.equal(reco.adoptPicks, true);
  assert.equal(reco.explicitChange, true);
  state = reco.state;
  // Repeating the same picks is a no-op, including when only selected_sku changed.
  const repeat = decideMirrorSync(state, {
    type: "reply",
    cardType: "explore",
    topSkus: ["sku-4", "sku-5"],
    activeConstraints: [...session, { key: "selected_sku", value: "sku-5" }],
  });
  assert.equal(repeat.adoptPicks, false);
  assert.equal(repeat.explicitChange, false);
  // A new chat/voice filter (even on a clarify card) re-filters the Mirror slate.
  const blue = decideMirrorSync(repeat.state, {
    type: "reply",
    cardType: "clarify",
    topSkus: [],
    activeConstraints: [...session, { key: "colors", value: ["Blue"] }],
  });
  assert.equal(blue.adoptPicks, false);
  assert.equal(blue.explicitChange, true);
  assert.deepEqual(blue.filters.colors, ["blue"]);
  // Delivery deadline changes are not visual and stay inert.
  const deadline = decideMirrorSync(blue.state, {
    type: "reply",
    cardType: "delivery",
    topSkus: [],
    activeConstraints: [
      ...session,
      { key: "colors", value: ["Blue"] },
      { key: "deadline_iso", value: "2026-12-25" },
    ],
  });
  assert.equal(deadline.explicitChange, false);
});

function dcg(grades) {
  return grades.reduce((sum, g, i) => sum + (g > 0 ? g / Math.log2(i + 2) : 0), 0);
}

function ndcgAt(grades, idealGains, k) {
  const ideal = dcg(idealGains.slice(0, k));
  return ideal > 0 ? dcg(grades.slice(0, k)) / ideal : 0;
}

const JUDGED_QUERIES = [
  {
    name: "blue round",
    constraints: [{ key: "shapes", value: ["Round"] }, { key: "colors", value: ["Blue"] }],
    judge: (it) => judgeAll([it.shape === "round", colorFamilies(it.color).includes("blue")], it.inStock),
  },
  {
    name: "transparent cat-eye",
    constraints: [{ key: "shapes", value: ["Cat Eye"] }, { key: "colors", value: ["Transparent"] }],
    judge: (it) => judgeAll([it.shape === "cat-eye", colorFamilies(it.color).includes("transparent")], it.inStock),
  },
  {
    name: "black square",
    constraints: [{ key: "shapes", value: ["Square"] }, { key: "colors", value: ["Black"] }],
    judge: (it) => judgeAll([it.shape === "square", colorFamilies(it.color).includes("black")], it.inStock),
  },
  {
    name: "gold aviator",
    constraints: [{ key: "shapes", value: ["Aviator"] }, { key: "colors", value: ["Gold"] }],
    judge: (it) => judgeAll([it.shape === "aviator", colorFamilies(it.color).includes("gold")], it.inStock),
  },
  {
    name: "round metal",
    constraints: [{ key: "shapes", value: ["Round"] }, { key: "material", value: ["Metal"] }],
    judge: (it) => judgeAll([it.shape === "round", /metal|titanium/i.test(`${it.materialFamily} ${it.material ?? ""}`)], it.inStock),
  },
  {
    name: "rimless geometric",
    constraints: [{ key: "frame_type", value: ["Rimless"] }, { key: "shapes", value: ["Geometric"] }],
    judge: (it) => judgeAll([it.rimType === "Rimless", it.shape === "geometric"], it.inStock),
  },
  {
    name: "blue under 1500",
    constraints: [{ key: "colors", value: ["Blue"] }, { key: "budget_paise", value: "150000" }],
    judge: (it) => judgeAll([colorFamilies(it.color).includes("blue"), it.price <= 1500], it.inStock),
  },
];

function judgeAll(hits, inStock) {
  const matched = hits.filter(Boolean).length;
  if (matched === hits.length) return inStock ? 3 : 2;
  if (matched === hits.length - 1 && inStock) return 1;
  return 0;
}

test("judged query set: constraint queries are relevant and ranked (nDCG@10 / recall@10)", () => {
  const profile = profileFor({ faceShape: "oval", faceWidthMm: 138 });
  const k = 10;
  let oldNdcg = 0;
  let newNdcg = 0;
  let newRecall = 0;
  const rows = [];
  for (const q of JUDGED_QUERIES) {
    const gains = new Map(slateCatalog.map((it) => [it.id, q.judge(it)]));
    const positive = [...gains.values()].filter((g) => g > 0).sort((a, b) => b - a);
    const relevant = [...gains.values()].filter((g) => g >= 2).length;
    // Before: the old Mirror pipeline ranked by appearance only and ignored chat constraints.
    const before = rankFrames(slateCatalog, profile, { limit: k });
    const beforeGrades = before.map((r) => gains.get(r.id) ?? 0);
    // After: the hybrid slate applies compiled chat/voice filters before fusion.
    const after = rankSlate({
      items: slateCatalog,
      profile,
      filters: compileSlateFilters(q.constraints),
      limit: k,
    }).recs;
    const afterGrades = after.map((r) => gains.get(r.id) ?? 0);
    const oldScore = ndcgAt(beforeGrades, positive, k);
    const newScore = ndcgAt(afterGrades, positive, k);
    const recall = Math.min(k, relevant) > 0 ? afterGrades.filter((g) => g >= 2).length / Math.min(k, relevant) : 1;
    oldNdcg += oldScore;
    newNdcg += newScore;
    newRecall += recall;
    rows.push({ query: q.name, oldNdcgAt10: +oldScore.toFixed(3), newNdcgAt10: +newScore.toFixed(3), newRecallAt10: +recall.toFixed(3) });
    assert.ok(newScore >= 0.9, `${q.name}: nDCG@10 ${newScore.toFixed(3)} below 0.9`);
    assert.ok(recall >= 0.9, `${q.name}: recall@10 ${recall.toFixed(3)} below 0.9`);
  }
  const meanOld = oldNdcg / JUDGED_QUERIES.length;
  const meanNew = newNdcg / JUDGED_QUERIES.length;
  const meanRecall = newRecall / JUDGED_QUERIES.length;
  console.log(
    `judged queries (${JUDGED_QUERIES.length}): mean nDCG@10 before=${meanOld.toFixed(3)} after=${meanNew.toFixed(3)}; mean recall@10 after=${meanRecall.toFixed(3)}`
  );
  for (const r of rows) console.log(`  ${r.query}: old nDCG@10=${r.oldNdcgAt10} new nDCG@10=${r.newNdcgAt10} recall@10=${r.newRecallAt10}`);
  assert.ok(meanNew >= 0.95, `mean nDCG@10 ${meanNew.toFixed(3)} below 0.95`);
  assert.ok(meanNew > meanOld + 0.3, "constraint ranking should clearly beat the unconstrained baseline");
});
