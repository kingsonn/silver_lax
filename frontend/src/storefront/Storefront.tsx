import { useEffect, useState } from "react";

type Product = {
  brand?: string;
  classification?: string;
  title: string;
  shape: string;
  color: string;
  type: string;
  size?: string;
  price_label: string;
};

const COLORS: Record<string, string> = {
  black: "#1c1c1c",
  brown: "#6f4423",
  tortoise: "#7b4a24",
  blue: "#2a5bd7",
  gold: "#c9a227",
  silver: "#9aa3ad",
  grey: "#6b7280",
  gray: "#6b7280",
  gunmetal: "#4b5563",
  green: "#2f6f4e",
  red: "#c0392b",
  pink: "#d96c8c",
  transparent: "#cbd5e1",
  clear: "#cbd5e1",
  white: "#e5e7eb",
  purple: "#7c3aed",
  orange: "#e67e22",
  yellow: "#e0b400",
  rose: "#b76e79",
};

const ART_TONES = ["#2a2432", "#202634", "#2c2620", "#1e2b27"];

declare global {
  interface Window {
    openFastShop?: (prefill?: string) => void;
  }
}

function colorOf(name: string | undefined) {
  const s = String(name || "").toLowerCase();
  for (const k of Object.keys(COLORS)) if (s.includes(k)) return COLORS[k];
  return "#e8b84b";
}

function GlassesSvg({ shape, color }: { shape: string; color: string }) {
  const c = colorOf(color);
  const s = String(shape || "").toLowerCase();
  const fill = "rgba(232,184,75,.12)";
  let lenses;
  if (s.includes("round")) {
    lenses = (
      <>
        <circle cx="82" cy="74" r="42" strokeWidth="9" fill={fill} />
        <circle cx="238" cy="74" r="42" strokeWidth="9" fill={fill} />
      </>
    );
  } else if (s.includes("cat")) {
    lenses = (
      <>
        <path d="M26 58 Q70 30 140 52 Q146 108 84 114 Q30 114 26 58Z" strokeWidth="9" fill={fill} />
        <path d="M294 58 Q250 30 180 52 Q174 108 236 114 Q290 114 294 58Z" strokeWidth="9" fill={fill} />
      </>
    );
  } else if (s.includes("aviator")) {
    lenses = (
      <>
        <path d="M28 46 Q80 40 140 48 Q134 112 82 116 Q32 112 28 46Z" strokeWidth="9" fill={fill} />
        <path d="M292 46 Q240 40 180 48 Q186 112 238 116 Q288 112 292 46Z" strokeWidth="9" fill={fill} />
      </>
    );
  } else if (s.includes("oval")) {
    lenses = (
      <>
        <ellipse cx="82" cy="74" rx="50" ry="36" strokeWidth="9" fill={fill} />
        <ellipse cx="238" cy="74" rx="50" ry="36" strokeWidth="9" fill={fill} />
      </>
    );
  } else if (s.includes("square")) {
    lenses = (
      <>
        <rect x="24" y="36" width="118" height="80" rx="14" strokeWidth="9" fill={fill} />
        <rect x="178" y="36" width="118" height="80" rx="14" strokeWidth="9" fill={fill} />
      </>
    );
  } else {
    lenses = (
      <>
        <rect x="26" y="44" width="116" height="68" rx="26" strokeWidth="9" fill={fill} />
        <rect x="178" y="44" width="116" height="68" rx="26" strokeWidth="9" fill={fill} />
      </>
    );
  }
  return (
    <svg viewBox="0 0 320 150" className="product-glasses" aria-hidden="true">
      <g fill="none" stroke={c} strokeLinecap="round" strokeLinejoin="round">
        {lenses}
        <path d="M140 64 Q160 50 180 64" strokeWidth="9" />
        <path d="M26 60 L6 44" strokeWidth="8" />
        <path d="M294 60 L314 44" strokeWidth="8" />
      </g>
    </svg>
  );
}

export default function Storefront({ onOpenMirror }: { onOpenMirror: () => void }) {
  const [products, setProducts] = useState<Product[] | null>(null);

  useEffect(() => {
    fetch("/api/featured")
      .then((r) => (r.ok ? r.json() : { products: [] }))
      .then((d) => setProducts(d.products || []))
      .catch(() => setProducts([]));
  }, []);

  return (
    <div className="shop-scroll">
      <div className="shop-inner">
        <section className="hero">
          <div className="hero-copy">
            <span className="eyebrow">Colors by Lenskart · Fast Shop · Mirror Try-On</span>
            <h1>
              Find your next pair, <span>fast.</span>
            </h1>
            <p className="hero-sub">
              Try frames live on your face in the mirror, then let the AI stylist pick, price and deliver the right
              pair without the guesswork.
            </p>
            <div className="hero-actions">
              <button className="btn-yellow" type="button" onClick={onOpenMirror}>
                Open Mirror Try-On
              </button>
              <button
                className="btn-ghost"
                type="button"
                onClick={() => window.openFastShop && window.openFastShop()}
              >
                Ask Fast Shop AI
              </button>
              <a className="btn-ghost" href="#frames">
                Browse frames
              </a>
            </div>
            <ul className="hero-points">
              <li>Live face-anchored try-on at 60 fps</li>
              <li>Prescription &amp; zero-power lens simulation</li>
              <li>Live stock, PIN &amp; delivery check</li>
            </ul>
          </div>
          <div className="hero-art" aria-hidden="true">
            <div className="blob"></div>
            <div className="hero-card hc-one">
              <svg viewBox="0 0 320 140" className="hero-glasses">
                <g fill="none" stroke="#e8b84b" strokeLinecap="round">
                  <rect x="26" y="34" width="112" height="76" rx="22" strokeWidth="10" fill="rgba(232,184,75,.14)" />
                  <rect x="182" y="34" width="112" height="76" rx="22" strokeWidth="10" fill="rgba(232,184,75,.14)" />
                  <path d="M138 62 Q160 48 182 62" strokeWidth="10" />
                  <path d="M26 58 L6 44 M294 58 L314 44" strokeWidth="8" />
                </g>
              </svg>
            </div>
            <div className="hero-card hc-two">
              <svg viewBox="0 0 320 140" className="hero-glasses">
                <g fill="none" stroke="#b07a4a" strokeLinecap="round">
                  <circle cx="82" cy="72" r="44" strokeWidth="10" fill="rgba(176,122,74,.16)" />
                  <circle cx="238" cy="72" r="44" strokeWidth="10" fill="rgba(176,122,74,.16)" />
                  <path d="M126 62 Q160 46 194 62" strokeWidth="10" />
                  <path d="M38 62 L6 44 M282 62 L314 44" strokeWidth="8" />
                </g>
              </svg>
            </div>
            <div className="hero-badge">
              Mirror mode
              <br />
              <strong>live &infin;</strong>
            </div>
          </div>
        </section>

        <section className="perks" id="perks" aria-label="Why Fast Shop">
          <div className="perk">
            <strong>Live mirror try-on</strong>
            <span>Frame anchored to your eyes, with lens simulation and lighting</span>
          </div>
          <div className="perk">
            <strong>Blue-cut &amp; anti-glare</strong>
            <span>Computer-friendly lenses at ask-only prices</span>
          </div>
          <div className="perk">
            <strong>Gold membership</strong>
            <span>Extra savings on frames and lenses</span>
          </div>
          <div className="perk">
            <strong>Try it in chat</strong>
            <span>Tell us face shape, budget, PIN — we do the rest</span>
          </div>
        </section>

        <section className="frames" id="frames">
          <div className="section-head">
            <div>
              <span className="eyebrow">Colors by Lenskart</span>
              <h2>Frames people are loving</h2>
            </div>
            <p className="section-note">Live from our catalogue · try them in the mirror or ask the AI stylist</p>
          </div>
          <div className="grid" id="product-grid" aria-live="polite">
            {products === null &&
              [0, 1, 2, 3].map((i) => <div className="product-card skeleton-card" key={i}></div>)}
            {products !== null && products.length === 0 && (
              <p className="section-note">Catalogue is loading — ask the AI stylist for frames.</p>
            )}
            {products?.map((p, i) => {
              const prompt = `Show me frames like ${p.brand ? p.brand + " " : ""}${p.shape} in ${p.color}, ${p.type}, ${p.size} size.`;
              return (
                <article className="product-card" key={p.title + "-" + i}>
                  <div className="product-art" style={{ background: ART_TONES[i % ART_TONES.length] }}>
                    <GlassesSvg shape={p.shape} color={p.color} />
                  </div>
                  <div className="product-body">
                    <span className="product-brand">
                      {p.brand || "Lenskart"} · {p.classification === "sunglasses" ? "Sunglasses" : "Eyeglasses"}
                    </span>
                    <h3 className="product-title">{p.title}</h3>
                    <div className="product-meta">
                      {p.shape} · {p.color} · {p.type}
                    </div>
                    <div className="product-foot">
                      <strong className="product-price">{p.price_label}</strong>
                      <button
                        className="product-cta"
                        type="button"
                        onClick={() => window.openFastShop && window.openFastShop(prompt)}
                      >
                        Ask AI &rarr;
                      </button>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        </section>

        <footer className="footer">
          <span>&copy; Lenskart Fast Shop demo</span>
          <span>Frames, lenses and prices checked live at checkout.</span>
        </footer>
      </div>
    </div>
  );
}
