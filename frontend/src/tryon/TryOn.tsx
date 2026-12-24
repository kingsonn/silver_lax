import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { useSession } from "../session/SessionState";
import { useChat } from "../chat/useChat";
import { FacetChipBar } from "../chat/ChatRail";
import { FilesetResolver, FaceLandmarker } from "@mediapipe/tasks-vision";
import { loadCatalog, type CatalogItem } from "./catalog";
import { analyseAppearance } from "./appearance";
import {
  FACE_SHAPE_LABELS,
  describePalette,
  describeSkin,
  type AppearanceProfile,
  type Recommendation,
} from "./recommend";
import {
  compileSlateFilters,
  filtersKey,
  nextSelectedSku,
  picksKey as dnaPicksKeyOf,
  rankSlate,
} from "./slate";
import {
  Smoother,
  PLANO,
  drawComposite,
  isPlano,
  placementFrom,
  type Landmark,
  type Placement,
  type Rx,
} from "./face";

type Phase = "loading" | "need-camera" | "running" | "error" | "empty";
type Panel = "none" | "details";
type TrackerWindow = Window & { __trackerPrefetch?: Record<string, Promise<Response>> };

// A live camera wobbles a few millimetres and skin/outfit readings flicker between
// buckets; only a persisted, meaningful change should re-rank the 10 picks.
function profileDrifted(locked: AppearanceProfile, next: AppearanceProfile): boolean {
  return (
    locked.faceShape !== next.faceShape ||
    Math.abs(locked.faceWidthMm - next.faceWidthMm) > 8 ||
    locked.skin.depth !== next.skin.depth ||
    locked.skin.undertone !== next.skin.undertone ||
    (locked.outfit?.label ?? "") !== (next.outfit?.label ?? "")
  );
}

// Used when the camera cannot start (insecure connection, no camera, permission
// blocked) so the picks rail still shows real in-stock frames instead of a dead end.
const BROWSE_PROFILE: AppearanceProfile = (() => {
  const skin = describeSkin([214, 170, 140], 0.5);
  return {
    faceShape: "oval",
    shapeConfidence: 0,
    ratios: { lengthWidth: 1.38, jawCheek: 0.82, foreheadCheek: 0.9 },
    faceWidthMm: 140,
    faceLengthMm: 193,
    skin,
    hair: null,
    outfit: null,
    palette: describePalette(skin, null, null),
    traits: [],
    observedAt: 0,
  };
})();

const SHAPE_LABELS: Record<string, string> = {
  round: "Round",
  square: "Square",
  rectangle: "Rectangle",
  oval: "Oval",
  "cat-eye": "Cat-eye",
  aviator: "Aviator",
  geometric: "Geometric",
  clubmaster: "Clubmaster",
};

const priceFmt = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  maximumFractionDigits: 0,
});

function money(v: number | undefined) {
  return typeof v === "number" ? priceFmt.format(v) : "—";
}
type LightPreset = { id: string; name: string; note: string; css: string };

const LIGHTS: LightPreset[] = [
  { id: "boutique", name: "Boutique", note: "Neutral indoor light", css: "none" },
];

const WASM_PATH = "/mediapipe";
const MODEL_URL = "/mediapipe/face_landmarker.task";
const GZIP_MODEL_URL = `${MODEL_URL}.gz`;
const ENGINE_GZ_URL = `${WASM_PATH}/vision_wasm_internal.wasm.gz`;
const STALL_MS = 30000;

function withTimeout<T>(p: Promise<T>, ms: number, what: string): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = window.setTimeout(
      () => reject(new Error(`${what} timed out after ${Math.round(ms / 1000)}s`)),
      ms
    );
    p.then(
      (v) => {
        window.clearTimeout(timer);
        resolve(v);
      },
      (e) => {
        window.clearTimeout(timer);
        reject(e);
      }
    );
  });
}

// Fetch a file as bytes, keeping the stall timer alive while bytes arrive.
async function fetchBytes(
  url: string,
  what: string,
  onProgress?: (loaded: number, total: number) => void
): Promise<Uint8Array> {
  const ctrl = new AbortController();
  let stall: number | undefined;
  const arm = () => {
    window.clearTimeout(stall);
    stall = window.setTimeout(() => ctrl.abort(), STALL_MS);
  };
  arm();
  try {
    const prefetch = (window as TrackerWindow).__trackerPrefetch;
    const started = prefetch?.[url];
    if (started && prefetch) delete prefetch[url];
    let res: Response;
    try {
      res = started
        ? await started
        : await fetch(url, { signal: ctrl.signal, mode: "cors", credentials: "same-origin" });
    } catch (e) {
      if (!started) throw e;
      res = await fetch(url, { signal: ctrl.signal, mode: "cors", credentials: "same-origin" });
    }
    if (!res.ok) throw new Error(`${what}: server returned ${res.status}`);
    const total = Number(res.headers.get("content-length") || 0);
    if (!res.body) return new Uint8Array(await res.arrayBuffer());
    const reader = res.body.getReader();
    const chunks: Uint8Array[] = [];
    let loaded = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      arm();
      chunks.push(value);
      loaded += value.length;
      onProgress?.(loaded, total);
    }
    const out = new Uint8Array(loaded);
    let pos = 0;
    for (const c of chunks) {
      out.set(c, pos);
      pos += c.length;
    }
    return out;
  } catch (e) {
    if (ctrl.signal.aborted) {
      throw new Error(`${what}: no data received for ${STALL_MS / 1000}s — check your connection`);
    }
    throw e;
  } finally {
    window.clearTimeout(stall);
  }
}

// Servers that detect `.gz` send it with Content-Encoding: gzip, so the browser
// hands us the already-decompressed bytes; otherwise gunzip them ourselves.
async function maybeGunzip(bytes: Uint8Array): Promise<Uint8Array> {
  if (bytes.length < 2 || bytes[0] !== 0x1f || bytes[1] !== 0x8b) return bytes;
  if (typeof DecompressionStream === "undefined") {
    throw new Error("this browser cannot unpack the compressed face tracker");
  }
  const ds = new DecompressionStream("gzip");
  const stream = new Blob([bytes as BlobPart]).stream().pipeThrough(ds);
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

const canGunzip = typeof DecompressionStream !== "undefined";

function mb(n: number) {
  return `${(n / 1048576).toFixed(1)} MB`;
}

interface EngineBytes {
  wasm: Uint8Array;
}

let landmarkerPromise: Promise<FaceLandmarker> | null = null;
let trackerNote: ((note: string) => void) | null = null;
const trackerProgress = (label: string, loaded: number, total: number) =>
  trackerNote?.(
    total && loaded <= total ? `${label} ${mb(loaded)} / ${mb(total)}…` : `${label} ${mb(loaded)}…`
  );

// Kick off the wasm + model downloads as soon as the bundle evaluates, in parallel with the fileset probe.
const prefetchedGz = canGunzip
  ? fetchBytes(ENGINE_GZ_URL, "Face tracker engine download", (l, t) =>
      trackerProgress("downloading face tracker engine", l, t)
    )
  : null;
const prefetchedModel = canGunzip
  ? fetchBytes(GZIP_MODEL_URL, "Face model download", (l, t) => trackerProgress("downloading face model", l, t))
  : null;
prefetchedGz?.catch(() => {});
prefetchedModel?.catch(() => {});

function loadLandmarker(onNote: (note: string) => void): Promise<FaceLandmarker> {
  if (landmarkerPromise) return landmarkerPromise;
  trackerNote = onNote;
  landmarkerPromise = (async () => {
    onNote("preparing the face tracker engine…");
    const progress = (label: string, loaded: number, total: number) =>
      onNote(total && loaded <= total ? `${label} ${mb(loaded)} / ${mb(total)}…` : `${label} ${mb(loaded)}…`);
    const filesPromise = FilesetResolver.forVisionTasks(WASM_PATH);
    const files = await filesPromise;
    let engine: EngineBytes | null = null;
    let model: Uint8Array | null = null;

    // The engine wasm (11 MB) is shipped gzip-compressed; download with progress so
    // a slow phone connection reports where it is instead of failing at a fixed timeout.
    const loadEngine = async () => {
      if (engine) return engine;
      const what = "Face tracker engine download";
      if (prefetchedGz && files.wasmBinaryPath === `${WASM_PATH}/vision_wasm_internal.wasm`) {
        const gz = await prefetchedGz;
        onNote("unpacking face tracker engine…");
        engine = { wasm: await maybeGunzip(gz) };
      } else if (canGunzip && files.wasmBinaryPath.endsWith(".wasm")) {
        onNote("downloading face tracker engine…");
        const gz = await fetchBytes(`${files.wasmBinaryPath}.gz`, what, (loaded, total) =>
          progress("downloading face tracker engine", loaded, total)
        );
        onNote("unpacking face tracker engine…");
        engine = { wasm: await maybeGunzip(gz) };
      } else {
        onNote("downloading face tracker engine…");
        engine = { wasm: await fetchBytes(files.wasmBinaryPath, what) };
      }
      return engine;
    };

    const loadModel = async () => {
      if (model) return model;
      const what = "Face model download";
      if (prefetchedModel) {
        model = await maybeGunzip(await prefetchedModel);
      } else if (canGunzip) {
        onNote("downloading face model…");
        const gz = await fetchBytes(GZIP_MODEL_URL, what, (loaded, total) =>
          progress("downloading face model", loaded, total)
        );
        model = await maybeGunzip(gz);
      } else {
        model = await fetchBytes(MODEL_URL, what);
      }
      return model;
    };

    const ua = navigator.userAgent;
    const appleMobile =
      /iP(hone|ad|od)/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
    // Graphics mode can stall in phone webviews; start with the reliable CPU tracker there
    const delegates: ("GPU" | "CPU")[] = appleMobile ? ["CPU", "GPU"] : ["GPU", "CPU"];
    const reasons: string[] = [];
    for (const delegate of delegates) {
      onNote(`starting the face tracker (${delegate === "GPU" ? "graphics" : "standard"} mode)…`);
      try {
        const [eng, mdl] = await Promise.all([loadEngine(), loadModel()]);
        // Hand the already-downloaded wasm straight to the MediaPipe loader (skips its own fetch)
        const scope = self as unknown as { Module?: Record<string, unknown> };
        scope.Module = { wasmBinary: eng.wasm };
        try {
          const lm = await withTimeout(
            FaceLandmarker.createFromOptions(files, {
              baseOptions: { modelAssetBuffer: mdl, delegate },
              runningMode: "VIDEO",
              numFaces: 1,
            }),
            delegate === "GPU" ? 25000 : 60000,
            `Tracker start (${delegate})`
          );
          onNote("");
          return lm;
        } finally {
          delete scope.Module;
        }
      } catch (e) {
        reasons.push(`${delegate}: ${e instanceof Error ? e.message : String(e)}`);
      }
    }
    throw new Error(reasons.join(" · "));
  })().catch((e) => {
    landmarkerPromise = null;
    throw e;
  });
  return landmarkerPromise;
}

function fmtDiopter(v: number) {
  return `${v < 0 ? "−" : "+"}${Math.abs(v).toFixed(2)}`;
}

function rxLabel(rx: Rx) {
  if (isPlano(rx)) return "Plano";
  if (Math.abs(rx.cyl) < 0.01) return `${fmtDiopter(rx.sph)} DS`;
  return `${fmtDiopter(rx.sph)} / ${fmtDiopter(rx.cyl)} × ${rx.axis}°`;
}

export default function App() {
  const [phase, setPhase] = useState<Phase>("loading");
  const [errMsg, setErrMsg] = useState<string | null>(null);
  const [items, setItems] = useState<CatalogItem[]>([]);
  const [index, setIndex] = useState(0);
  const [frozen, setFrozen] = useState<string | null>(null);
  const [faceSeen, setFaceSeen] = useState(false);
  const {
    selectedSku,
    setSelectedSku,
    appearanceProfile,
    setAppearanceProfile,
    rankProfile,
    setRankProfile,
    rx,
    setRx,
    setChatOpen,
    chatOpen,
    messages,
    setPrefill,
    dnaPicks,
    setDnaPicks,
    activeConstraints,
    likedSkus,
    toggleLikedSku,
    setMirrorActive,
    tuning,
    setTuning,
  } = useSession();
  const { send: sendFacetTurn, busy: facetBusy } = useChat();
  const [panel, setPanel] = useState<Panel>("none");
  const [modelState, setModelState] = useState<"loading" | "ready" | "failed">("loading");
  const [cameraOff, setCameraOff] = useState<string | null>(null);
  const [modelNote, setModelNote] = useState("");
  const [modelErr, setModelErr] = useState<string | null>(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [detectErr, setDetectErr] = useState<string | null>(null);
  const appearance = appearanceProfile;
  const setAppearance = setAppearanceProfile;
  const selectedId = selectedSku;

  // The slate is a pure function of profile, likes, chat/voice constraints and chat picks.
  // It never depends on which frame is selected, so selecting or swiping can never reshuffle it.
  const rawFilters = useMemo(() => compileSlateFilters(activeConstraints), [activeConstraints]);
  const filterKey = filtersKey(rawFilters);
  const filters = useMemo(() => rawFilters, [filterKey]);
  const chatPicksKey = dnaPicksKeyOf(dnaPicks);
  const slateProfile = rankProfile ?? (cameraOff ? BROWSE_PROFILE : null);
  const recs = useMemo(() => {
    if (!slateProfile || !items.length) return [] as Recommendation[];
    return rankSlate({
      items,
      profile: slateProfile,
      liked: likedSkus,
      filters,
      dnaPicks,
      limit: 10,
    }).recs;
  }, [items, slateProfile, likedSkus, filters, dnaPicks]);

  const videoRef = useRef<HTMLVideoElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const renderSeqRef = useRef(0);
  const frozenImgRef = useRef<HTMLImageElement | null>(null);
  const landmarkerRef = useRef<FaceLandmarker | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const rafRef = useRef<number | null>(null);
  const smootherRef = useRef(new Smoother(0.35));
  const imgCache = useRef(new Map<string, HTMLImageElement>());
  const lastSeenRef = useRef(0);
  // MediaPipe VIDEO mode rejects non-increasing timestamps; keep one clock for
  // both paths so switching photo -> camera can never go backwards.
  const tsRef = useRef(0);
  const frozenRef = useRef(false);
  const drawingRef = useRef(false);
  const placementRef = useRef<{ pl: Placement; at: number } | null>(null);
  const rxRef = useRef<Rx>(PLANO);
  const indexRef = useRef(0);
  const itemsRef = useRef<CatalogItem[]>([]);
  const lastAnalyseRef = useRef(0);
  const analysisSigRef = useRef("");
  const recsRef = useRef<Recommendation[]>([]);
  const selectedIdRef = useRef<string | null>(null);
  const lockedProfileRef = useRef<AppearanceProfile | null>(null);
  const lockedAtRef = useRef(0);
  const driftCountRef = useRef(0);
  const picksGridRef = useRef<HTMLDivElement>(null);
  const centeredOnceRef = useRef<string | null>(null);
  const likedRef = useRef<string[]>(likedSkus);
  const tunePendingRef = useRef(false);
  const scrollRafRef = useRef<number | null>(null);
  const scrollIdleTimerRef = useRef<number | null>(null);
  const userDrivingRef = useRef(false);
  const programmaticUntilRef = useRef(0);
  const prevFilterKeyRef = useRef<string | null>(null);
  const prevPicksKeyRef = useRef<string>(chatPicksKey);
  likedRef.current = likedSkus;

  frozenRef.current = frozen !== null;
  rxRef.current = rx;
  indexRef.current = index;
  itemsRef.current = items;
  recsRef.current = recs;
  selectedIdRef.current = selectedId;

  const item = items[index];
  const light = LIGHTS[0];
  const activeId = selectedId ?? recs[0]?.id ?? item?.id ?? null;
  const activeRec = recs.find((r) => r.id === activeId) ?? recs[0] ?? null;
  const slateOrder = recs.map((r) => r.id).join("|");

  const orderThisFrame = (skuOverride?: string) => {
    const sku = skuOverride ?? selectedSku ?? items[index]?.id;
    if (!sku) return;
    setSelectedSku(sku);
    setPanel("none");
    setChatOpen(true);
    setPrefill("Check price and availability for the frame I'm wearing");
  };
  const liked = activeId ? likedSkus.includes(activeId) : false;
  const tuneFromLikes = (skus: string[]) => {
    setDnaPicks([]);
    if (!skus.length) {
      tunePendingRef.current = false;
      setTuning(false);
      return;
    }
    tunePendingRef.current = true;
    setTuning(true);
  };
  const toggleLike = (sku: string) => {
    const prev = likedRef.current;
    const next = prev.includes(sku) ? prev.filter((s) => s !== sku) : [...prev, sku];
    likedRef.current = next;
    toggleLikedSku(sku);
    tuneFromLikes(next);
  };

  useEffect(() => {
    setMirrorActive(phase === "running");
    return () => setMirrorActive(false);
  }, [phase, setMirrorActive]);

  const getImage = useCallback((c: CatalogItem): Promise<HTMLImageElement> => {
    const cached = imgCache.current.get(c.id);
    if (cached && cached.complete) return Promise.resolve(cached);
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.src = c.image;
      img.onload = () => {
        imgCache.current.set(c.id, img);
        resolve(img);
      };
      img.onerror = () => reject(new Error(`frame image failed: ${c.image}`));
    });
  }, []);

  // draw one composed frame (video or frozen photo) onto the canvas
  const renderOnce = useCallback(
    async (source: HTMLVideoElement | HTMLImageElement, live: boolean) => {
      const canvas = canvasRef.current;
      const lm = landmarkerRef.current;
      if (!canvas || !lm || !itemsRef.current.length || drawingRef.current) return;
      drawingRef.current = true;
      const seq = ++renderSeqRef.current;
      try {
        const srcW = live ? (source as HTMLVideoElement).videoWidth : (source as HTMLImageElement).naturalWidth;
        const srcH = live ? (source as HTMLVideoElement).videoHeight : (source as HTMLImageElement).naturalHeight;
        if (!srcW || !srcH) return;
        if (canvas.width !== srcW || canvas.height !== srcH) {
          canvas.width = srcW;
          canvas.height = srcH;
        }
        // the landmarker runs in VIDEO mode for both paths; it accepts image elements
        let faces: Landmark[][] = [];
        try {
          const detectTs = Math.max(tsRef.current + 1, performance.now());
          const result = lm.detectForVideo(source, detectTs);
          tsRef.current = detectTs;
          faces = result.faceLandmarks ?? [];
          setDetectErr(null);
        } catch (e) {
          // a detection failure must never kill the loop silently — show why
          setDetectErr(e instanceof Error ? e.message : String(e));
          return;
        }
        const ctx = canvas.getContext("2d");
        if (!ctx) return;
        ctx.clearRect(0, 0, srcW, srcH);

        if (faces.length > 0) {
          lastSeenRef.current = Date.now();
          setFaceSeen(true);
          const pl = placementFrom(faces[0], srcW, srcH);
          const smoothed = smootherRef.current.next(pl);
          placementRef.current = { pl: { ...smoothed }, at: Date.now() };
          if (Date.now() - lastAnalyseRef.current > (live ? 700 : 0)) {
            lastAnalyseRef.current = Date.now();
            const next = analyseAppearance(source, srcW, srcH, faces[0], pl);
            if (next) {
              const sig = [
                next.faceShape,
                Math.round(next.faceWidthMm / 3),
                next.skin.depth,
                next.skin.undertone,
                Math.round(next.skin.warmth * 8),
                next.palette.label,
                next.outfit?.label ?? "",
              ].join("|");
              if (sig !== analysisSigRef.current) {
                analysisSigRef.current = sig;
                setAppearance(next);
              }
            }
          }
          const frameItem = itemsRef.current[indexRef.current];
          const img = await getImage(frameItem);
          if (seq !== renderSeqRef.current) return;
          const latestFrame = itemsRef.current[indexRef.current];
          if (latestFrame && latestFrame.id !== frameItem.id) return;
          // clear again after the async image load so only one frame layer can ever be visible
          ctx.clearRect(0, 0, srcW, srcH);
          drawComposite(ctx, img, frameItem, smoothed, srcW, srcH, {
            mirrored: true,
            source,
            rx: rxRef.current,
          });
        } else {
          smootherRef.current.reset();
          if (Date.now() - lastSeenRef.current > 600) {
            placementRef.current = null;
            setFaceSeen(false);
          }
        }
      } finally {
        drawingRef.current = false;
      }
    },
    [getImage]
  );

  // live render loop
  useEffect(() => {
    if (phase !== "running" || frozen) return;
    let alive = true;
    const loop = () => {
      if (!alive) return;
      const video = videoRef.current;
      if (video && video.readyState >= 2) {
        renderOnce(video, true);
      }
      rafRef.current = requestAnimationFrame(loop);
    };
    rafRef.current = requestAnimationFrame(loop);
    return () => {
      alive = false;
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
    };
  }, [phase, frozen, renderOnce]);

  // frozen-photo render (re-runs when the active frame or prescription changes)
  useEffect(() => {
    if (phase !== "running" || !frozen || modelState !== "ready") return;
    const img = frozenImgRef.current;
    if (!img || !img.complete) return;
    renderOnce(img, false);
  }, [phase, frozen, index, items, rx, renderOnce, modelState]);

  // face model loads in the background; the UI shows as soon as the catalog is in
  useEffect(() => {
    let alive = true;
    setModelState("loading");
    setModelErr(null);
    setModelNote("");
    loadLandmarker((note) => {
      if (alive) setModelNote(note);
    })
      .then((lm) => {
        if (!alive) return;
        landmarkerRef.current = lm;
        setModelState("ready");
      })
      .catch((e) => {
        if (!alive) return;
        setModelErr(e instanceof Error ? e.message : String(e));
        setModelState("failed");
      });
    return () => {
      alive = false;
    };
  }, [loadAttempt]);

  // catalog preload only — never blocks the first screen
  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const cat = await loadCatalog();
        if (!alive) return;
        if (cat.length === 0) {
          setPhase("empty");
          return;
        }
        setItems(cat);
        setPhase("need-camera");
        await Promise.all(cat.slice(0, 3).map((c) => getImage(c).catch(() => null)));
      } catch (e) {
        if (alive) {
          setErrMsg(e instanceof Error ? e.message : String(e));
          setPhase("error");
        }
      }
    })();
    return () => {
      alive = false;
    };
  }, [getImage]);

  const resetMatch = useCallback(() => {
    lastAnalyseRef.current = 0;
    analysisSigRef.current = "";
    lockedProfileRef.current = null;
    lockedAtRef.current = 0;
    driftCountRef.current = 0;
    setAppearance(null);
    setRankProfile(null);
    setDnaPicks([]);
    setSelectedSku(null);
    prevPicksKeyRef.current = "";
    prevFilterKeyRef.current = null;
    centeredOnceRef.current = null;
  }, [setDnaPicks, setSelectedSku]);

  const isMobilePicker = () =>
    typeof window !== "undefined" && window.matchMedia("(max-width: 1023px)").matches;

  const activeIdRef = useRef<string | null>(null);
  activeIdRef.current = activeId;

  const centerPick = useCallback((id: string, smooth: boolean) => {
    const grid = picksGridRef.current;
    if (!grid || !isMobilePicker()) return;
    const cards = Array.from(grid.querySelectorAll<HTMLElement>("[data-rec-id]"));
    const card = cards.find((el) => el.dataset.recId === id);
    if (!card) return;
    const gr = grid.getBoundingClientRect();
    const cr = card.getBoundingClientRect();
    const left = grid.scrollLeft + (cr.left + cr.width / 2) - (gr.left + gr.width / 2);
    if (Math.abs(left - grid.scrollLeft) < 1.5) return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const behavior: ScrollBehavior = smooth && !reduce ? "smooth" : "auto";
    // Scroll events fired by our own centring must not be read back as the user swiping.
    programmaticUntilRef.current = performance.now() + (behavior === "smooth" ? 520 : 140);
    grid.scrollTo({ left, behavior });
  }, []);

  const selectFrame = useCallback((nextItem: CatalogItem, nextIndex: number) => {
    selectedIdRef.current = nextItem.id;
    setSelectedSku(nextItem.id);
    setIndex(nextIndex);
  }, [setSelectedSku]);

  // Mobile: whatever card sits under the fixed centre is the worn frame, live while sliding.
  const pickNearestCentre = useCallback(() => {
    const grid = picksGridRef.current;
    if (!grid || !isMobilePicker()) return;
    if (performance.now() < programmaticUntilRef.current) return;
    const gr = grid.getBoundingClientRect();
    const mid = gr.left + gr.width / 2;
    let bestId: string | null = null;
    let bestDist = Infinity;
    grid.querySelectorAll<HTMLElement>("[data-rec-id]").forEach((el) => {
      const r = el.getBoundingClientRect();
      const d = Math.abs(r.left + r.width / 2 - mid);
      if (d < bestDist) {
        bestDist = d;
        bestId = el.dataset.recId ?? null;
      }
    });
    if (!bestId || bestId === activeIdRef.current) return;
    const rec = recsRef.current.find((r) => r.id === bestId);
    if (rec) selectFrame(rec.item, rec.itemIndex);
  }, [selectFrame]);

  const onPicksScroll = useCallback(() => {
    if (scrollRafRef.current !== null) return;
    scrollRafRef.current = window.requestAnimationFrame(() => {
      scrollRafRef.current = null;
      pickNearestCentre();
    });
  }, [pickNearestCentre]);

  const onPickInteract = useCallback(() => {
    // A touch, drag or wheel hands the rail back to the user at once.
    programmaticUntilRef.current = 0;
    userDrivingRef.current = true;
    if (scrollIdleTimerRef.current !== null) window.clearTimeout(scrollIdleTimerRef.current);
    scrollIdleTimerRef.current = window.setTimeout(() => {
      userDrivingRef.current = false;
      scrollIdleTimerRef.current = null;
    }, 180);
  }, []);

  const onPickTap = useCallback(
    (rec: Recommendation) => {
      userDrivingRef.current = false;
      programmaticUntilRef.current = 0;
      selectFrame(rec.item, rec.itemIndex);
      centerPick(rec.id, true);
    },
    [centerPick, selectFrame]
  );

  useEffect(
    () => () => {
      if (scrollRafRef.current !== null) window.cancelAnimationFrame(scrollRafRef.current);
      if (scrollIdleTimerRef.current !== null) window.clearTimeout(scrollIdleTimerRef.current);
    },
    []
  );

  // Keep the chosen frame centred unless the user is driving the rail (swiping live).
  // Re-centres when the slate reorders under a kept selection (e.g. after like-tuning).
  useEffect(() => {
    if (!activeId) return;
    if (userDrivingRef.current) return;
    centerPick(activeId, centeredOnceRef.current !== null && centeredOnceRef.current !== activeId);
    centeredOnceRef.current = activeId;
  }, [activeId, slateOrder, centerPick]);

  // Lock the profile used for ranking once per face so live jitter cannot shuffle the picks.
  useEffect(() => {
    if (!appearance) return;
    const locked = lockedProfileRef.current;
    if (!locked) {
      lockedProfileRef.current = appearance;
      lockedAtRef.current = Date.now();
      driftCountRef.current = 0;
      setRankProfile(appearance);
      return;
    }
    if (!profileDrifted(locked, appearance)) {
      driftCountRef.current = 0;
      return;
    }
    driftCountRef.current += 1;
    // require a sustained change (~2s at 700ms analysis cadence) before re-ranking
    if (driftCountRef.current >= 3 && Date.now() - lockedAtRef.current > 2000) {
      lockedProfileRef.current = appearance;
      lockedAtRef.current = Date.now();
      driftCountRef.current = 0;
      setRankProfile(appearance);
    }
  }, [appearance]);

  // Reconcile selection and the tuning indicator when the slate changes for a real
  // reason. The slate excludes selection from its inputs, so this can never loop.
  useEffect(() => {
    if (tunePendingRef.current) {
      tunePendingRef.current = false;
      setTuning(false);
    }
    if (!recs.length) return;
    const prevFilter = prevFilterKeyRef.current;
    const prevPicks = prevPicksKeyRef.current;
    prevFilterKeyRef.current = filterKey;
    prevPicksKeyRef.current = chatPicksKey;
    const filterChanged = prevFilter !== null && prevFilter !== filterKey;
    const picksExplicit = chatPicksKey !== "" && chatPicksKey !== prevPicks;
    const cause = filterChanged || picksExplicit ? "explicit" : "profile";
    const cur = selectedIdRef.current;
    const next = nextSelectedSku(cur, recs, cause);
    if (next && next !== cur) {
      selectedIdRef.current = next;
      setSelectedSku(next);
    }
  }, [recs, filterKey, chatPicksKey, setTuning, setSelectedSku]);

  useEffect(() => {
    const id = selectedId ?? recs[0]?.id;
    if (!id || !items.length) return;
    const target = items.findIndex((it) => it.id === id);
    if (target >= 0 && target !== indexRef.current) setIndex(target);
  }, [recs, selectedId, items]);

  const enableCamera = useCallback(async () => {
    setErrMsg(null);
    setCameraOff(null);
    resetMatch();
    lastAnalyseRef.current = Date.now();
    const noCamera = (msg: string) => {
      setCameraOff(msg);
      setPhase("running");
    };
    if (!navigator.mediaDevices?.getUserMedia) {
      noCamera(
        "Live camera needs a secure HTTPS connection. Browse the picks and order below, or open this page over HTTPS to try on live."
      );
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "user", width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      });
      streamRef.current = stream;
      const video = videoRef.current;
      if (!video) return;
      video.srcObject = stream;
      await video.play();
      setFrozen(null);
      placementRef.current = null;
      setPhase("running");
    } catch (e) {
      const name = e instanceof Error ? e.name : "";
      if (name === "NotAllowedError" || name === "SecurityError") {
        noCamera(
          "Camera permission was blocked. Allow camera access in your browser to try on live, or browse the picks and order below."
        );
      } else if (name === "NotFoundError" || name === "OverconstrainedError") {
        noCamera(
          "No camera was found on this device. Browse the picks and order below, or open this page on a phone with a camera."
        );
      } else {
        setErrMsg(
          e instanceof Error
            ? `Camera could not start (${e.name}). ${e.message}`
            : "Camera could not start."
        );
        setPhase("error");
      }
    }
  }, [resetMatch]);

  // stop camera when leaving
  useEffect(
    () => () => {
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
      streamRef.current?.getTracks().forEach((t) => t.stop());
    },
    []
  );

  const go = useCallback(
    (d: number) => {
      const ranked = recsRef.current;
      if (ranked.length) {
        const current = selectedIdRef.current ?? ranked[0].id;
        const pos = Math.max(0, ranked.findIndex((r) => r.id === current));
        const next = ranked[(pos + d + ranked.length) % ranked.length];
        selectFrame(next.item, next.itemIndex);
        return;
      }
      const list = itemsRef.current;
      if (!list.length) return;
      const nextIndex = (indexRef.current + d + list.length) % list.length;
      selectFrame(list[nextIndex], nextIndex);
    },
    [selectFrame]
  );

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName;
      const onControl = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
      if (onControl && e.key !== "Escape") return;
      if (e.key === "ArrowLeft") go(-1);
      if (e.key === "ArrowRight") go(1);
      if (e.key === "Escape") {
        setPanel("none");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [go]);

  const showFrozen = useCallback(
    (src: string) => {
      const img = new Image();
      img.onload = () => {
        resetMatch();
        smootherRef.current.reset();
        lastSeenRef.current = Date.now();
        placementRef.current = null;
        frozenImgRef.current = img;
        streamRef.current?.getTracks().forEach((t) => t.stop());
        if (videoRef.current) videoRef.current.srcObject = null;
        setFrozen(src);
        setPhase("running");
        // draw once the effect below sees it
        setTimeout(() => renderOnce(img, false), 50);
      };
      img.src = src;
    },
    [renderOnce, resetMatch]
  );

  const running = phase === "running";

  const bagCount = (() => {
    const seen = new Set<string>();
    let count = 0;
    for (const m of messages) {
      const c = m.reply?.card;
      if (c?.type !== "order" || c.idempotent_replay) continue;
      const key = c.cart_id ?? m.id;
      if (seen.has(key)) continue;
      seen.add(key);
      count += c.items?.length || 1;
    }
    return count;
  })();

  return (
    <div className="app">
      <h1 className="sr-only">Lenskart Fast Shop — Mirror try-on</h1>
      {running && (
        <header className="lm-header">
          <div className="lm-brand">
            <span className="lm-logo" aria-hidden="true">
              <svg viewBox="0 0 24 24" width="22" height="22">
                <circle cx="7" cy="13" r="3.6" fill="none" stroke="currentColor" strokeWidth="2" />
                <circle cx="17" cy="13" r="3.6" fill="none" stroke="currentColor" strokeWidth="2" />
                <path d="M10.6 13h2.8M3.4 13c.4-1.4 1.4-2 2.4-2M20.6 13c-.4-1.4-1.4-2-2.4-2" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
              </svg>
            </span>
            <span className="lm-brand-copy">
              <strong>Lenskart</strong>
              <small>LIVE MIRROR</small>
            </span>
          </div>
          <div className="lm-header-right">
            <button
              type="button"
              className="lm-pill lm-bag"
              aria-label={`Open bag and order history, ${bagCount} item${bagCount === 1 ? "" : "s"}`}
              onClick={() => setChatOpen(true)}
            >
              <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
                <path d="M6 8h12l1 12H5L6 8zm3 0V6a3 3 0 0 1 6 0v2" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
              <span>Bag ({bagCount})</span>
              {bagCount > 0 && <i className="lm-bag-dot" aria-hidden="true" />}
            </button>
          </div>
        </header>
      )}
      <div className="stage-wrap">
        <div className="stage" style={{ "--stage-filter": light.css } as CSSProperties}>
          <video
            ref={videoRef}
            className="feed"
            style={{ display: running && !frozen && !cameraOff ? "block" : "none" }}
            playsInline
            muted
            autoPlay
          />
          <canvas ref={canvasRef} className="overlay" />

          {running && !isPlano(rx) && (
            <div className="rx-badge" aria-live="polite">
              Rx simulated · {rxLabel(rx)}
            </div>
          )}
          {running && !frozen && !faceSeen && (
            <div
              className={`rear-note${cameraOff || modelState === "failed" || detectErr ? " wide" : ""}`}
              role={cameraOff ? "status" : undefined}
            >
              {cameraOff ? (
                cameraOff
              ) : detectErr ? (
                `Tracking error: ${detectErr}`
              ) : modelState === "loading" ? (
                `Camera is live — ${modelNote || "preparing face tracking…"}`
              ) : modelState === "failed" ? (
                <>
                  <span>Face tracking failed to load: {modelErr || "unknown error"}</span>
                  <button
                    type="button"
                    className="note-btn"
                    onClick={() => setLoadAttempt((n) => n + 1)}
                  >
                    Retry
                  </button>
                </>
              ) : (
                "Looking for your face — center it in view"
              )}
            </div>
          )}

          {phase === "loading" && (
            <div className="loading">
              <div className="ring" />
              <div>
                Preparing the mirror
                <br />
                <small>loading frames and face model…</small>
              </div>
            </div>
          )}

          {phase === "empty" && (
            <div className="loading">
              <div className="error">
                <h2>No frames in the catalog</h2>
                <p>Add frame cutouts and a catalog.json under public/frames, then reload the mirror.</p>
                <button className="btn btn-primary" onClick={() => location.reload()}>
                  Reload catalog
                </button>
              </div>
            </div>
          )}

          {phase === "need-camera" && (
            <div className="loading need-camera">
              <div className="landing-card">
                <span
                  className={`landing-ai landing-ai--${modelState}`}
                  role="img"
                  aria-label="AI try-on"
                >
                  <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true">
                    <path
                      d="M12 2.6l1.7 4.9 4.9 1.7-4.9 1.7L12 15.8l-1.7-4.9-4.9-1.7 4.9-1.7L12 2.6zM18.7 14.4l.8 2.3 2.3.8-2.3.8-.8 2.3-.8-2.3-2.3-.8 2.3-.8.8-2.3z"
                      fill="currentColor"
                    />
                  </svg>
                </span>
                <p className="eyebrow">Fast Shop Mirror</p>
                <h2 className="need-title">Every Frame</h2>
                <p className="need-copy">Live try-on, fitted to your face in real time.</p>
                <button className="btn btn-primary landing-cta" onClick={enableCamera}>
                  Enable Camera
                </button>
              </div>
            </div>
          )}

          {phase === "error" && (
            <div className="loading">
              <div className="error" role="alert">
                <h2>The mirror hit a snag</h2>
                <p>{errMsg}</p>
                <button
                  className="btn btn-primary"
                  onClick={() => {
                    setPhase(items.length ? "need-camera" : "loading");
                    if (!landmarkerRef.current) location.reload();
                  }}
                >
                  Try again
                </button>
              </div>
            </div>
          )}
        </div>
      </div>

      {panel === "details" && item && (
        <section className="sheet sheet-detail" aria-label="Frame details">
          <div className="sheet-head">
            <h2>{item.name}</h2>
            <button className="sheet-close" onClick={() => setPanel("none")} aria-label="Close frame details">
              Done
            </button>
          </div>
          <div className="detail-top">
            <div className="detail-thumb">
              <img src={item.image} alt={`${item.name} frame, front view`} />
            </div>
            <div className="detail-head">
              <p className="detail-brand">
                {item.brand}
                {item.collection ? ` · ${item.collection}` : ""}
              </p>
              <p className="detail-code">{item.code}</p>
              <p className="detail-price">
                <strong>{money(item.price)}</strong>
                {typeof item.mrp === "number" && typeof item.price === "number" && item.mrp > item.price && (
                  <>
                    <s>{money(item.mrp)}</s>
                    {item.discountPct ? <span className="detail-save">{item.discountPct}% off</span> : null}
                  </>
                )}
              </p>
              {typeof item.rating === "number" && item.rating > 0 && (
                <p className="detail-rating">
                  {item.rating.toFixed(1)} / 5 · {item.ratingCount ?? 0} ratings
                </p>
              )}
            </div>
          </div>
          {item.badges && item.badges.length > 0 && (
            <div className="tag-row" aria-label="Included services">
              {item.badges.map((b) => (
                <span key={b} className="tag">
                  {b}
                </span>
              ))}
            </div>
          )}
          <dl className="spec-grid">
            <div>
              <dt>Shape</dt>
              <dd>{SHAPE_LABELS[item.shape] ?? item.shape}</dd>
            </div>
            <div>
              <dt>Rim</dt>
              <dd>{item.rimType}</dd>
            </div>
            <div>
              <dt>Frame colour</dt>
              <dd>
                <span className="swatch swatch-inline" style={{ background: item.colorHex || "#444" }} />
                {item.color}
              </dd>
            </div>
            <div>
              <dt>Temple colour</dt>
              <dd>
                <span className="swatch swatch-inline" style={{ background: item.templeHex || "#444" }} />
                {item.templeColor}
              </dd>
            </div>
            <div>
              <dt>Material</dt>
              <dd>{item.material}</dd>
            </div>
            <div>
              <dt>Size</dt>
              <dd>
                {item.frameSize} · {item.frameWidthMm} mm wide
              </dd>
            </div>
            <div>
              <dt>Lens · bridge · temple</dt>
              <dd>{item.dimensions} mm</dd>
            </div>
            <div>
              <dt>Lens opening</dt>
              <dd>
                {item.lensWidthMm} × {item.lensHeightMm} mm
              </dd>
            </div>
            <div>
              <dt>Weight</dt>
              <dd>{item.weightGrams} g</dd>
            </div>
            <div>
              <dt>Suited for</dt>
              <dd>{item.gender}</dd>
            </div>
            <div>
              <dt>Lens</dt>
              <dd>{item.lensColor}</dd>
            </div>
            <div>
              <dt>Availability</dt>
              <dd>{item.stockBadge}</dd>
            </div>
          </dl>
          {item.includedLens && <p className="sheet-note">{item.includedLens}</p>}
          {item.tags && item.tags.length > 0 && (
            <div className="tag-row" aria-label="Style tags">
              {item.tags.slice(0, 10).map((t) => (
                <span key={t} className="tag tag-soft">
                  {t}
                </span>
              ))}
            </div>
          )}
          {item.colorSwatches && item.colorSwatches.length > 0 && (
            <div className="swatch-row">
              <span className="spec-label">Colours on Lenskart ({item.swatchCount ?? item.colorSwatches.length})</span>
              <span className="swatches">
                {item.colorSwatches.map((s, i) => (
                  <span
                    key={`${s.colorCode ?? i}-${i}`}
                    className="swatch"
                    style={{ background: s.hex || "#444" }}
                    title={s.name || undefined}
                  />
                ))}
              </span>
            </div>
          )}
          <div className="detail-actions">
            <button type="button" className="btn btn-primary" onClick={() => orderThisFrame(item.id)}>
              Order this frame
            </button>
            {item.productUrl && (
              <a className="btn" href={item.productUrl} target="_blank" rel="noreferrer">
                View on Lenskart
              </a>
            )}
          </div>
          <p className="sheet-note">
            Scraped from lenskart.com · {item.imageSource === "3d-render" ? "rendered from the 3D frame model" : "drawn from the product dimensions and materials"}
          </p>
        </section>
      )}

      {running && (
        <section className={`picks${chatOpen ? " is-hidden" : ""}`} aria-label="Personal frame picks">
          <div className="picks-head">
            <h2 className="picks-title">
              {filters.active
                ? "Matching your request"
                : dnaPicks.length
                  ? "10 FrameDNA matches"
                  : "Recommended for you"}
            </h2>
            {tuning && (
              <span className="tuning-pill picks-tuning" role="status" aria-live="polite">
                <i className="tuning-spin" aria-hidden="true" />
                Tuning picks
              </span>
            )}
          </div>

          <FacetChipBar
            constraints={activeConstraints}
            onRemove={(text) => {
              void sendFacetTurn(text);
            }}
            busy={facetBusy}
          />

          <div id="lm-picks-toolbar" className="picks-toolbar" />

          {(appearance || dnaPicks.length > 0 || cameraOff) && recs.length > 0 ? (
            <>
              {item && (
                <div className="pick-current">
                  <div className="pick-current-copy">
                    <span className="pick-current-name" title={item.name}>
                      Wearing: {item.name}
                    </span>
                    <span className="pick-current-meta">
                      {SHAPE_LABELS[item.shape] ?? item.shape} · {money(item.price)}
                      {activeRec ? ` · ${activeRec.matchPct}% match` : ""}
                    </span>
                  </div>
                  <div className="pick-current-actions">
                    <button
                      type="button"
                      className={`pick-like-btn${liked ? " on" : ""}`}
                      aria-pressed={liked}
                      aria-label={liked ? "Remove this frame from your tuning list" : "Like this frame for tuning"}
                      title={liked ? "Liked — in tuning list" : "Like this frame to tune picks"}
                      onClick={() => activeId && toggleLike(activeId)}
                    >
                      <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
                        <path
                          d="M12 20.3l-1.4-1.3C5.4 14.2 2.6 11.7 2.6 8.6 2.6 6.1 4.5 4.2 7 4.2c1.5 0 2.9.7 3.8 1.9.9-1.2 2.3-1.9 3.8-1.9 2.5 0 4.4 1.9 4.4 4.4 0 3.1-2.8 5.6-8 10.4L12 20.3z"
                          fill={liked ? "currentColor" : "none"}
                          stroke="currentColor"
                          strokeWidth="1.8"
                          strokeLinejoin="round"
                        />
                      </svg>
                    </button>
                    <button
                      type="button"
                      className="pick-order-btn"
                      aria-label="Order this frame"
                      onClick={() => orderThisFrame(item.id)}
                    >
                      Order Now
                    </button>
                  </div>
                {item.stockBadge && (
                  <span className="pick-current-stock">
                    <span aria-hidden="true">✓</span> {item.stockBadge}
                  </span>
                )}
                <button
                  type="button"
                  className="pick-detail-btn"
                  aria-expanded={panel === "details"}
                  onClick={() => setPanel((p) => (p === "details" ? "none" : "details"))}
                >
                  Details
                </button>
              </div>
            )}

            <div className="picks-window">
              <span className="picks-centre" aria-hidden="true" />
              <div
                ref={picksGridRef}
                className="picks-grid"
                role="group"
                aria-label="10 recommended frames"
                onScroll={onPicksScroll}
                onTouchStart={onPickInteract}
                onPointerDown={onPickInteract}
                onWheel={onPickInteract}
              >
              {recs.map((rec, i) => {
                const isOn = rec.id === activeId;
                return (
                  <button
                    key={rec.id}
                    type="button"
                    data-rec-id={rec.id}
                    className={`pick-card${isOn ? " on" : ""}`}
                    aria-pressed={isOn}
                    aria-label={`${rec.item.name}, ${money(rec.item.price)}, ${rec.matchPct}% match${isOn ? ", wearing" : ""}`}
                    onClick={() => onPickTap(rec)}
                  >
                    {(rec.pinned || i === 0) && (
                      <span className="pick-badge">{rec.pinned ? "Your pick" : "Top pick"}</span>
                    )}
                    {isOn && (
                      <span className="pick-check" aria-hidden>
                        ✓
                      </span>
                    )}
                    <span className="pick-img">
                      <img src={rec.item.image} alt="" loading="lazy" draggable={false} />
                    </span>
                    <span className="pick-name" title={rec.item.name}>
                      {SHAPE_LABELS[rec.item.shape] ?? rec.item.shape}
                    </span>
                    <span className="pick-foot">
                      <span>{money(rec.item.price)}</span>
                    </span>
                  </button>
                );
              })}
              </div>
            </div>

            {activeRec?.reasons[0] && (
              <div className="picks-note">
                <i className="picks-note-dot" aria-hidden="true" />
                <span>{activeRec.reasons[0]}</span>
              </div>
            )}
          </>
          ) : (
            <div className="picks-loading" aria-live="polite" aria-label="Reading your features">
              <p className="picks-empty-copy">
                {faceSeen
                  ? "Reading your face shape, skin tone and outfit on this device…"
                  : "Center your face in the mirror to get picks tuned to you."}
              </p>
            </div>
          )}
        </section>
      )}

    </div>
  );
}
