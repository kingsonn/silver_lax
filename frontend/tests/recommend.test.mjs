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
