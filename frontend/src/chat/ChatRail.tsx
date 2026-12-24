import { useEffect, useMemo, useRef, useState, type ChangeEvent } from "react";
import { createPortal } from "react-dom";
import { useSession } from "../session/SessionState";
import { useChat } from "./useChat";
import { useVoice, type VoiceStatus } from "./useVoice";
import type { AgentCard, AgentReply, ChatMessage, OfferItem, OptionItem } from "./types";
import { facetChips } from "../tryon/slate";

export function FacetChipBar({
  constraints,
  onRemove,
  busy,
}: {
  constraints: unknown;
  onRemove: (text: string) => void;
  busy?: boolean;
}) {
  const chips = useMemo(() => facetChips(constraints), [constraints]);
  if (!chips.length) return null;
  return (
    <div className="facet-chips" role="group" aria-label="Active filters">
      {chips.map((chip) => (
        <button
          key={chip.key}
          type="button"
          className="facet-chip"
          disabled={busy}
          title={chip.removeText.replace(/^remove the /, "Remove ")}
          aria-label={`Remove ${chip.dimension} filter: ${chip.label}`}
          onClick={() => onRemove(chip.removeText)}
        >
          <span className="facet-chip-k">{chip.label}</span>
          <span className="facet-chip-x" aria-hidden="true">
            ×
          </span>
        </button>
      ))}
    </div>
  );
}

const VOICE_LABELS: Record<VoiceStatus, string> = {
  idle: "Voice ready",
  connecting: "Connecting voice…",
  listening: "Listening — just speak",
  thinking: "Thinking…",
  speaking: "Speaking — speak to interrupt",
  error: "Voice unavailable",
};

function MicIcon({ muted }: { muted?: boolean }) {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
      <rect x="9" y="3" width="6" height="11" rx="3" fill="none" stroke="currentColor" strokeWidth="2" />
      {muted ? (
        <path d="M5 5l14 14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      ) : (
        <path d="M5.5 11a6.5 6.5 0 0013 0M12 17.5V21M8.5 21h7" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      )}
    </svg>
  );
}

function paiseInr(paise: number | null | undefined): string {
  const value = Number(paise || 0) / 100;
  return `₹${value.toFixed(2)}`;
}

function inr(paise: number | null | undefined): string {
  if (paise == null || Number.isNaN(Number(paise))) return "—";
  return `₹${Math.round(Number(paise) / 100).toLocaleString("en-IN")}`;
}

function thumbUrl(o: OptionItem): string {
  return `/frames/${o.sku_id}.webp`;
}

function remoteThumbUrl(o: OptionItem): string | null {
  return o.image_url ? `/img?u=${encodeURIComponent(o.image_url)}` : null;
}

const START_PROMPTS: { label: string; text: string }[] = [
  { label: "Under ₹3,000 rimless", text: "Find rimless frames under ₹3,000" },
  { label: "Best for my face", text: "Which frames suit my face shape best?" },
  { label: "Order the frame I'm wearing", text: "Order the frame I'm wearing" },
  { label: "Delivery to 560001", text: "Deliver to PIN 560001" },
];

function offersList(offers: OfferItem[] | undefined) {
  if (!offers?.length) return null;
  return (
    <ul className="rail-offers">
      {offers.map((o, i) => (
        <li key={`${o.code ?? o.offer_code ?? i}`}>
          <span className={`rail-pill ${o.gold_required ? "warn" : "ok"}`}>
            {o.gold_required ? "Gold" : "Open"}
          </span>
          <span>{o.title ?? o.code ?? o.offer_code}</span>
        </li>
      ))}
    </ul>
  );
}

function ProductCard({
  o,
  active,
  onSelect,
  onChoose,
}: {
  o: OptionItem;
  active: boolean;
  onSelect: (sku: string) => void;
  onChoose: (o: OptionItem) => void;
}) {
  const [src, setSrc] = useState(() => thumbUrl(o));
  return (
    <div
      className={`rail-opt${active ? " is-active" : ""}`}
      role="button"
      tabIndex={0}
      aria-pressed={active}
      onClick={() => onSelect(o.sku_id)}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onSelect(o.sku_id);
        }
      }}
    >
      <div className="rail-opt-thumb">
        <img
          src={src}
          alt={o.title ?? o.sku_id}
          loading="lazy"
          onError={() => {
            const remote = remoteThumbUrl(o);
            if (remote && src !== remote) setSrc(remote);
          }}
        />
      </div>
      <div className="rail-opt-body">
        <div className="rail-opt-title">{o.title ?? o.sku_id}</div>
        <div className="rail-opt-meta">
          {[o.brand, o.frame_color, o.frame_shape, o.frame_size].filter(Boolean).join(" · ")}
        </div>
        <div className="rail-opt-meta">
          {[o.lens_label, o.eta_label].filter(Boolean).join(" · ")}
        </div>
        {o.explanation && <div className="rail-dna-why">{o.explanation}</div>}
        <div className="rail-opt-foot">
          <span className="rail-price tabular">
            {o.total_label ?? o.price_label ?? inr(o.total_paise ?? o.final_payable_paise)}
          </span>
          <span className="rail-opt-badges">
            {(o.badges ?? []).slice(0, 2).map((b) => (
              <span className="rail-pill" key={b}>
                {b}
              </span>
            ))}
          </span>
        </div>
      </div>
      <button
        type="button"
        className="rail-chip primary"
        onClick={(e) => {
          e.stopPropagation();
          onChoose(o);
        }}
      >
        Choose
      </button>
    </div>
  );
}

function Totals({
  subtotal,
  discount,
  goldConsent,
  goldFee,
  goldActive,
  noGoldTotal,
  total,
}: {
  subtotal?: number | null;
  discount?: number | null;
  goldConsent?: boolean;
  goldFee?: number;
  goldActive?: boolean;
  noGoldTotal?: number | null;
  total?: number | null;
}) {
  const hasGoldSaving = !!goldConsent && noGoldTotal != null && total != null && noGoldTotal !== total;
  return (
    <div className="rail-totals">
      {subtotal != null && (
        <div>
          <span>Frames + lenses subtotal</span>
          <span className="tabular">{inr(subtotal)}</span>
        </div>
      )}
      {!!discount && (
        <div>
          <span>{goldConsent ? "Gold offer saving" : "Eligible offer saving"}</span>
          <span className="tabular">−{inr(discount)}</span>
        </div>
      )}
      {goldConsent && !!goldFee && (
        <div>
          <span>Gold membership (charged once)</span>
          <span className="tabular">+{inr(goldFee)}</span>
        </div>
      )}
      {goldConsent && goldActive && (
        <div>
          <span>Gold membership</span>
          <span className="rail-sub">Already active · ₹0</span>
        </div>
      )}
      {!goldConsent && (
        <div>
          <span>Gold membership</span>
          <span className="rail-sub">Not added · ₹0</span>
        </div>
      )}
      {hasGoldSaving && (
        <div>
          <span>Without Gold → With Gold</span>
          <span className="tabular">
            {inr(noGoldTotal)} → {inr(total)}
          </span>
        </div>
      )}
      <div className="grand">
        <span>Total payable</span>
        <span className="tabular">{inr(total)}</span>
      </div>
    </div>
  );
}

function PinForm({ onSend, busy, initial }: { onSend: (text: string) => void; busy: boolean; initial?: string }) {
  const [pin, setPin] = useState(initial ?? "");
  const [err, setErr] = useState<string | null>(null);
  const valid = /^\d{6}$/.test(pin);
  return (
    <form
      className="rail-inline-form"
      onSubmit={(e) => {
        e.preventDefault();
        if (!valid) {
          setErr("Enter a 6-digit delivery PIN.");
          return;
        }
        setErr(null);
        onSend(`PIN ${pin}`);
      }}
    >
      <label htmlFor="rail-pin-input">Delivery PIN</label>
      <div className="rail-inline-row">
        <input
          id="rail-pin-input"
          inputMode="numeric"
          autoComplete="postal-code"
          maxLength={6}
          placeholder="6-digit PIN"
          value={pin}
          onChange={(e) => {
            setPin(e.target.value.replace(/\D/g, "").slice(0, 6));
            if (err) setErr(null);
          }}
          aria-invalid={!!err}
          aria-describedby={err ? "rail-pin-err" : undefined}
        />
        <button type="submit" className="rail-btn primary" disabled={busy || !valid}>
          Save PIN
        </button>
      </div>
      {err && (
        <p className="rail-inline-err" id="rail-pin-err" role="alert">
          {err}
        </p>
      )}
    </form>
  );
}

function RxForm({ onSend, busy }: { onSend: (text: string) => void; busy: boolean }) {
  const [v, setV] = useState({
    rsph: "",
    rcyl: "",
    raxis: "",
    lsph: "",
    lcyl: "",
    laxis: "",
    pd: "",
  });
  const [err, setErr] = useState<string | null>(null);
  const set = (k: keyof typeof v) => (e: ChangeEvent<HTMLInputElement>) => {
    setV((p) => ({ ...p, [k]: e.target.value }));
    if (err) setErr(null);
  };
  const num = (s: string) => (/^[+-]?\d+(\.\d+)?$/.test(s.trim()) ? s.trim() : null);
  const submit = () => {
    const rsph = num(v.rsph);
    const lsph = num(v.lsph);
    if (rsph == null || lsph == null) {
      setErr("Right and left SPH are required numbers (e.g. -2.00).");
      return;
    }
    const parts = [
      `R SPH ${rsph}`,
      num(v.rcyl) != null ? `CYL ${v.rcyl.trim()}` : "",
      num(v.raxis) != null ? `AXIS ${v.raxis.trim()}` : "",
      `L SPH ${lsph}`,
      num(v.lcyl) != null ? `CYL ${v.lcyl.trim()}` : "",
      num(v.laxis) != null ? `AXIS ${v.laxis.trim()}` : "",
    ].filter(Boolean);
    const pd = num(v.pd);
    if (pd != null) parts.push(`PD ${pd}`);
    setErr(null);
    onSend(parts.join(", "));
  };
  return (
    <form
      className="rail-inline-form"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <span className="rail-inline-label">Prescription (dioptres)</span>
      <div className="rail-rx-grid">
        <span />
        <span>SPH</span>
        <span>CYL</span>
        <span>AXIS</span>
        <span className="rail-rx-eye">Right</span>
        <input aria-label="Right SPH" inputMode="decimal" placeholder="-2.00" value={v.rsph} onChange={set("rsph")} />
        <input aria-label="Right CYL" inputMode="decimal" placeholder="0.00" value={v.rcyl} onChange={set("rcyl")} />
        <input aria-label="Right AXIS" inputMode="numeric" placeholder="90" value={v.raxis} onChange={set("raxis")} />
        <span className="rail-rx-eye">Left</span>
        <input aria-label="Left SPH" inputMode="decimal" placeholder="-2.25" value={v.lsph} onChange={set("lsph")} />
        <input aria-label="Left CYL" inputMode="decimal" placeholder="0.00" value={v.lcyl} onChange={set("lcyl")} />
        <input aria-label="Left AXIS" inputMode="numeric" placeholder="180" value={v.laxis} onChange={set("laxis")} />
      </div>
      <div className="rail-inline-row">
        <input
          aria-label="Pupillary distance in mm"
          inputMode="decimal"
          placeholder="PD mm (optional)"
          value={v.pd}
          onChange={set("pd")}
        />
        <button type="submit" className="rail-btn primary" disabled={busy}>
          Save Rx
        </button>
      </div>
      {err && (
        <p className="rail-inline-err" role="alert">
          {err}
        </p>
      )}
    </form>
  );
}

function ClarifyForm({
  card,
  onSend,
  busy,
}: {
  card: AgentCard;
  onSend: (text: string) => void;
  busy: boolean;
}) {
  const missing = card.missing ?? [];
  const field = card.failing_field ?? card.ask ?? missing[0] ?? "";
  const wantsPincode = field === "pincode" || missing.includes("pincode");
  const wantsRx =
    field === "rx" ||
    field === "prescription_format" ||
    field === "saved_rx" ||
    missing.some((m) => m.startsWith("rx") || m === "prescription_format" || m === "saved_rx");
  const fieldKeys = (card.fields ?? []).map((f) => f.key);
  const allMissing = [...missing, ...fieldKeys];
  const wants = (...keys: string[]) =>
    allMissing.some((m) => keys.includes(m)) ||
    keys.includes(field) ||
    (!card.ask && (keys.includes(String(card.ask)) || keys.includes(field)));
  const replies: [string, string][] = [];
  if (wants("frame_size")) replies.push(["Narrow", "Narrow frame size"], ["Medium", "Medium frame size"], ["Wide", "Wide frame size"]);
  if (wants("lens_mode")) replies.push(["Zero power · blue-cut", "Zero power, blue-cut lenses"], ["I have a prescription", "I have a prescription"]);
  if (wants("lens")) replies.push(
    ["Zero power", "Zero power"],
    ["Blue-cut", "Blue-cut lens"],
    ["Single vision", "Single vision lens"],
    ["Bifocal", "Bifocal lens"],
    ["Progressive", "Progressive lens"],
  );
  if (wants("frame_type")) replies.push(["Full Rim", "Full Rim"], ["Half Rim", "Half Rim"], ["Rimless", "Rimless"]);
  if (wants("budget")) replies.push(["Under ₹2,000", "budget under ₹2,000"], ["Under ₹3,500", "budget under ₹3,500"], ["No budget limit", "no budget limit"]);
  if (wants("delivery")) replies.push(["Today", "deliver today"], ["Tomorrow", "deliver tomorrow"], ["This weekend", "deliver this weekend"], ["Anytime", "anytime delivery"]);
  if (wants("face_shape")) replies.push(["Oval", "Oval face"], ["Round", "Round face"], ["Square", "Square face"]);
  if (wants("complexion")) replies.push(["Fair", "Fair complexion"], ["Medium", "Medium complexion"], ["Wheatish", "Wheatish complexion"], ["Dusky", "Dusky complexion"]);
  return (
    <>
      {wantsPincode && <PinForm onSend={onSend} busy={busy} initial={card.pincode} />}
      {wantsRx && <RxForm onSend={onSend} busy={busy} />}
      {replies.length > 0 && (
        <div className="rail-chips">
          {replies.map(([label, text]) => (
            <button type="button" className="rail-chip" key={label} disabled={busy} onClick={() => onSend(text)}>
              {label}
            </button>
          ))}
        </div>
      )}
    </>
  );
}

function MessageCard({
  reply,
  busy,
  onSend,
  collapseProducts = false,
  leadText,
  streaming = false,
}: {
  reply: AgentReply;
  busy: boolean;
  onSend: (text: string) => void;
  collapseProducts?: boolean;
  leadText?: string;
  streaming?: boolean;
}) {
  const { selectedSku, setSelectedSku, syncContextToBackend } = useSession();
  const card: AgentCard = reply.card ?? {};
  const type = card.type ?? "unknown";

  const selectSku = (sku: string) => {
    setSelectedSku(sku);
    void syncContextToBackend();
  };
  const choose = (o: OptionItem) => onSend(`Go with ${o.sku_id}`);

  const renderOptions = (opts: OptionItem[] | undefined) => {
    if (!opts?.length) return null;
    return (
      <div className="rail-opts">
        {opts.map((o) => (
          <ProductCard key={o.sku_id} o={o} active={selectedSku === o.sku_id} onSelect={selectSku} onChoose={choose} />
        ))}
      </div>
    );
  };
  const renderHistoryOptions = (opts: OptionItem[] | undefined) => {
    if (!opts?.length) return null;
    if (!collapseProducts) return renderOptions(opts);
    return (
      <details className="rail-earlier-picks">
        <summary>Earlier picks · {opts.length} frames</summary>
        {renderOptions(opts)}
      </details>
    );
  };

  const checks = card.guard_checks;
  const pinOk = !checks || checks.pin_serviceable !== false;
  const budgetOk = !checks || checks.budget_ok !== false;
  const codOk = !checks || checks.cod_eligible !== false;

  return (
    <div className={`rail-card type-${type}`}>
      {(leadText ?? card.question ?? card.summary) && (
        <p className="rail-lead">
          {leadText ?? card.question ?? card.summary}
          {streaming && <span className="rail-lead-caret" aria-hidden="true" />}
        </p>
      )}

      {type === "options" && renderHistoryOptions(card.options)}

      {type === "explore" && (
        <>
          {card.lens_suggestion?.label && (
            <p className="rail-sub">
              Lens suggestion: {card.lens_suggestion.label} — optional, not added to your order.
            </p>
          )}
          {renderHistoryOptions(card.options)}
          {!!(card.chips ?? []).length && (
            <div className="rail-chips">
              {(card.chips ?? []).map((c) => (
                <button
                  type="button"
                  className="rail-chip"
                  key={c.id ?? c.label}
                  disabled={busy}
                  onClick={() => onSend(c.text ?? c.label)}
                >
                  {c.label}
                </button>
              ))}
            </div>
          )}
        </>
      )}

      {type === "delivery" && (
        <>
          <div className="rail-delivery-box">
            <div className="rail-delivery-head">
              <span className="rail-opt-title">{card.title ?? card.sku_id}</span>
              <span className={`rail-pill ${card.in_stock ? "ok" : "danger"}`}>
                {card.in_stock ? `In stock · ${card.stock_qty ?? 0}` : "Out of stock"}
              </span>
            </div>
            <dl className="rail-kv">
              <div>
                <dt>Deliver to</dt>
                <dd>
                  PIN {card.pincode}
                  {card.city ? ` · ${card.city}` : ""}
                </dd>
              </div>
              {card.eta_label && (
                <div>
                  <dt>Estimated delivery</dt>
                  <dd>{card.eta_label}</dd>
                </div>
              )}
              {card.total_paise != null && (
                <div>
                  <dt>Frame + lens</dt>
                  <dd>
                    {inr(card.frame_paise)} + {card.lens_label ?? "Lens"} {inr(card.lens_paise ?? 0)}
                    {card.offer_paise ? ` − Offer ${inr(card.offer_paise)}` : ""} ={" "}
                    {card.total_label ?? inr(card.total_paise)}
                  </dd>
                </div>
              )}
            </dl>
          </div>
          <div className="rail-actions">
            <button
              type="button"
              className="rail-btn outline"
              disabled={busy}
              onClick={() => onSend("show me frames")}
            >
              Keep Exploring
            </button>
            <button
              type="button"
              className="rail-btn primary"
              disabled={busy}
              onClick={() => onSend("Order the one I'm wearing")}
            >
              Add Rx &amp; Order
            </button>
          </div>
        </>
      )}

      {type === "cart" && (
        <>
          {(card.items ?? []).length === 0 ? (
            <p className="rail-sub">
              Your bag is empty. Open a frame on the Mirror and say "add this to my bag".
            </p>
          ) : (
            <dl className="rail-kv cart-kv">
              {(card.items ?? []).map((it, i) => (
                <div key={`${it.id ?? it.sku_id ?? i}`}>
                  <dt>
                    {it.num ?? i + 1}. {it.title}
                  </dt>
                  <dd>
                    {it.lens_label ?? "Lens to choose"}
                    {it.rx_summary ? ` · Rx ${it.rx_summary}` : ""} · {inr(it.total_paise)}
                    {" "}
                    <button
                      type="button"
                      className="rail-chip"
                      disabled={busy}
                      onClick={() => onSend(`remove item ${it.num ?? i + 1} from my bag`)}
                    >
                      Remove
                    </button>
                  </dd>
                </div>
              ))}
              {card.total_paise != null && (
                <div>
                  <dt>Bag total</dt>
                  <dd>{card.total_label ?? inr(card.total_paise)}</dd>
                </div>
              )}
            </dl>
          )}
          <div className="rail-actions">
            {(card.items ?? []).length > 0 && (
              <button
                type="button"
                className="rail-btn primary"
                disabled={busy}
                onClick={() => onSend("checkout my bag")}
              >
                Checkout bag
              </button>
            )}
            {(card.items ?? []).length > 0 && (
              <button
                type="button"
                className="rail-btn ghost"
                disabled={busy}
                onClick={() => onSend("clear my bag")}
              >
                Clear bag
              </button>
            )}
          </div>
        </>
      )}

      {type === "clarify" && (
        <>
          {card.locked && Object.keys(card.locked).length > 0 && (
            <p className="rail-sub">
              Already noted:{" "}
              {Object.entries(card.locked)
                .filter(([, v]) => v !== null && v !== "" && v !== false)
                .slice(0, 8)
                .map(([k, v]) => `${k.replace(/_/g, " ")} ${String(v)}`)
                .join(" · ")}
            </p>
          )}
          <ClarifyForm card={card} onSend={onSend} busy={busy} />
        </>
      )}

      {type === "confirm" && (
        <>
          {(card.items ?? []).length > 0 && (
            <dl className="rail-kv">
              {(card.items ?? []).map((it, i) => (
                <div key={`${it.sku_id ?? i}`}>
                  <dt>{it.wearer_label || "You"}</dt>
                  <dd>
                    {it.title} · {it.lens_label ?? it.lens_type ?? "Lens"} · {inr(it.total_paise)}
                  </dd>
                </div>
              ))}
              {card.pincode && (
                <div>
                  <dt>Deliver to</dt>
                  <dd>
                    PIN {card.pincode}
                    {card.eta_label ? ` · ${card.eta_label}` : ""}
                  </dd>
                </div>
              )}
            </dl>
          )}
          <Totals
            subtotal={card.subtotal_paise}
            discount={card.discount_paise}
            goldConsent={card.gold_consent}
            goldFee={card.gold_fee_paise}
            goldActive={!!card.has_active_gold}
            noGoldTotal={card.no_gold_total_paise}
            total={card.total_paise}
          />
          {checks && (
            <div className="rail-chips">
              <span className={`rail-pill ${pinOk ? "ok" : "danger"}`}>{pinOk ? "PIN serviceable" : "PIN unserviceable"}</span>
              <span className={`rail-pill ${budgetOk ? "ok" : "danger"}`}>{budgetOk ? "Within budget" : "Over budget"}</span>
              <span className={`rail-pill ${codOk ? "ok" : "warn"}`}>{codOk ? "COD available" : "Prepaid only"}</span>
            </div>
          )}
          <div className="rail-actions">
            {(!pinOk || !budgetOk) && (
              <>
                <button type="button" className="rail-btn primary" disabled={busy} onClick={() => onSend("Change PIN")}>
                  Change PIN
                </button>
                <button type="button" className="rail-btn ghost" disabled={busy} onClick={() => onSend("Cancel")}>
                  Cancel
                </button>
              </>
            )}
            {pinOk && budgetOk && (
              <>
                <button
                  type="button"
                  className="rail-btn primary"
                  disabled={busy}
                  onClick={() => onSend("Confirm order. Pay online.")}
                >
                  {card.payment_status === "PAID_DEMO" ? "Confirm order · Pay online" : "Pay Online"}
                </button>
                {codOk && (
                  <button
                    type="button"
                    className="rail-btn outline"
                    disabled={busy}
                    onClick={() => onSend("Confirm order. COD.")}
                  >
                    Cash on Delivery
                  </button>
                )}
                <button type="button" className="rail-btn ghost" disabled={busy} onClick={() => onSend("Cancel")}>
                  Cancel
                </button>
              </>
            )}
          </div>
        </>
      )}

      {type === "order" && (
        <>
          <div className="rail-order-head">
            <span className="rail-pill ok">
              {card.idempotent_replay ? "Order already placed" : "Order placed"}
            </span>
            {card.cart_id && <span className="rail-code">{card.cart_id}</span>}
          </div>
          <dl className="rail-kv">
            {(card.items ?? []).map((it, i) => (
              <div key={`${it.sku_id ?? i}`}>
                <dt>{it.wearer_label || "You"}</dt>
                <dd>
                  {it.title} · {it.lens_label ?? it.lens_type ?? "Lens"} · {inr(it.total_paise)}
                </dd>
              </div>
            ))}
            {card.payment_label && (
              <div>
                <dt>Payment</dt>
                <dd>{card.payment_label}</dd>
              </div>
            )}
            {card.eta_label && (
              <div>
                <dt>Delivery</dt>
                <dd>{card.eta_label}</dd>
              </div>
            )}
            {card.pincode && (
              <div>
                <dt>Deliver to</dt>
                <dd>PIN {card.pincode}</dd>
              </div>
            )}
            {!!(card.applied_offers ?? []).length && (
              <div>
                <dt>Offers applied</dt>
                <dd>
                  {(card.applied_offers ?? [])
                    .map((o) => o.title ?? o.offer_code ?? o.code ?? "")
                    .filter(Boolean)
                    .join(", ") || "Applied"}
                </dd>
              </div>
            )}
          </dl>
          <Totals
            subtotal={card.subtotal_paise}
            discount={card.discount_paise}
            goldConsent={card.gold_consent}
            goldFee={card.gold_fee_paise}
            goldActive={!!card.has_active_gold}
            noGoldTotal={card.no_gold_total_paise}
            total={card.final_payable_paise ?? card.total_paise}
          />
          <p className="rail-sub">
            {card.idempotent_replay
              ? "This is the same order — no duplicate charge."
              : "Nothing else is charged on delivery."}
          </p>
          <div className="rail-actions">
            <button
              type="button"
              className="rail-btn outline"
              disabled={busy}
              onClick={() => onSend("Show order details")}
            >
              View findings
            </button>
            <button
              type="button"
              className="rail-btn primary"
              disabled={busy}
              onClick={() => onSend("show me frames")}
            >
              Keep exploring
            </button>
          </div>
        </>
      )}

      {(type === "recover" || type === "price_changed") && (() => {
        const reason = String(card.reason ?? "");
        const isCod = reason === "COD_NOT_ELIGIBLE" || /COD/i.test(reason);
        const isStock = /OUT_OF_STOCK|ROLLED_BACK|STOCK/i.test(reason);
        const isPin = /PIN|ETA/i.test(reason);
        const isBudget = /BUDGET/i.test(reason);
        return (
          <>
            {!isCod && card.reason && <p className="rail-sub">{reason.replace(/_/g, " ")}</p>}
            {(card.old_total_paise != null || card.new_total_paise != null) && (
              <p className="rail-sub tabular">
                {card.old_total_paise != null ? inr(card.old_total_paise) : "—"} →{" "}
                {card.new_total_paise != null ? inr(card.new_total_paise) : "—"}
                {card.delta_paise != null && ` (${card.delta_paise > 0 ? "+" : ""}${inr(Math.abs(card.delta_paise))})`}
              </p>
            )}
            {type === "price_changed" && (
              <p className="rail-sub">Price changed before payment — nothing was charged.</p>
            )}
            {isStock && <p className="rail-sub">Stock ran out before payment — nothing was charged. Pick an in-stock alternative:</p>}
            {isCod && (
              <p className="rail-sub tabular">
                Order total {inr(card.total_paise)} is above the COD limit
                {card.cod_max_paise != null ? ` of ${inr(Number(card.cod_max_paise))}` : ""}.
              </p>
            )}
            {renderOptions(card.alternatives)}
            <div className="rail-actions">
              {type === "price_changed" && (
                <button
                  type="button"
                  className="rail-btn primary"
                  disabled={busy}
                  onClick={() => onSend("Confirm order. Pay online.")}
                >
                  Accept new price & pay online
                </button>
              )}
              {isCod && (
                <button
                  type="button"
                  className="rail-btn primary"
                  disabled={busy}
                  onClick={() => onSend("Confirm order. Pay online.")}
                >
                  Pay online instead
                </button>
              )}
              {isPin && (
                <button type="button" className="rail-btn primary" disabled={busy} onClick={() => onSend("Change PIN")}>
                  Change PIN
                </button>
              )}
              {isBudget && (
                <button type="button" className="rail-btn primary" disabled={busy} onClick={() => onSend("Raise budget")}>
                  Raise budget
                </button>
              )}
              {isStock && !(card.alternatives ?? []).length && (
                <button type="button" className="rail-btn primary" disabled={busy} onClick={() => onSend("Show similar frames")}>
                  Show similar frames
                </button>
              )}
              <button type="button" className="rail-btn ghost" disabled={busy} onClick={() => onSend("Cancel")}>
                Cancel
              </button>
            </div>
          </>
        );
      })()}

      {type === "no_match" && (
        <>
          {card.reason && <p className="rail-sub">{String(card.reason).replace(/_/g, " ")}</p>}
          {renderOptions(card.alternatives)}
          <div className="rail-actions">
            <button
              type="button"
              className="rail-btn primary"
              disabled={busy}
              onClick={() => onSend("show me frames")}
            >
              Keep exploring
            </button>
          </div>
        </>
      )}

      {type === "basket_compare" && (
        <>
          <div className="rail-compare">
            <div className="rail-compare-box">
              <h4>Basket A · no Gold</h4>
              <div className="rail-price tabular">{card.basket_a_label ?? inr(card.basket_a_total_paise)}</div>
            </div>
            <div
              className={`rail-compare-box${
                (card.basket_b_total_paise ?? Infinity) < (card.basket_a_total_paise ?? Infinity) ? " best" : ""
              }`}
            >
              <h4>Basket B · with Gold</h4>
              <div className="rail-price tabular">{card.basket_b_label ?? inr(card.basket_b_total_paise)}</div>
              <p className="rail-sub">Includes {inr(card.gold_fee_paise)} Gold membership.</p>
            </div>
          </div>
          {!!card.gold_savings_paise && card.gold_savings_paise > 0 && (
            <p className="rail-sub">Basket B saves {inr(card.gold_savings_paise)} today.</p>
          )}
          <div className="rail-actions">
            <button type="button" className="rail-btn primary" disabled={busy} onClick={() => onSend("Yes, add Gold")}>
              Add Gold & continue
            </button>
            <button type="button" className="rail-btn ghost" disabled={busy} onClick={() => onSend("No Gold")}>
              No thanks
            </button>
          </div>
        </>
      )}

      {type === "gold_advice" && (
        <>
          <div className="rail-compare">
            <div className={`rail-compare-box${card.worth_it ? "" : " best"}`}>
              <h4>Without Gold</h4>
              <div className="rail-price tabular">{inr(card.no_gold_total_paise)}</div>
            </div>
            <div className={`rail-compare-box${card.worth_it ? " best" : ""}`}>
              <h4>With Gold</h4>
              <div className="rail-price tabular">{inr(card.gold_total_paise)}</div>
              <p className="rail-sub">Includes {inr(card.gold_fee_paise)} membership fee.</p>
            </div>
          </div>
          <div className="rail-actions">
            <button type="button" className="rail-btn primary" disabled={busy} onClick={() => onSend("Yes, add Gold")}>
              Add Gold
            </button>
            <button type="button" className="rail-btn ghost" disabled={busy} onClick={() => onSend("No Gold")}>
              No thanks
            </button>
          </div>
        </>
      )}

      {type === "offers" && (
        <>
          {offersList(card.offers)}
          {card.gold_fee_label && (
            <p className="rail-sub">
              Gold membership: {card.gold_fee_label} one-time. COD up to {card.cod_max_label ?? "—"}. Prices are re-checked
              live before payment.
            </p>
          )}
        </>
      )}

      {type === "eta_block" && (
        <>
          {renderOptions(card.options)}
          <div className="rail-actions">
            <button
              type="button"
              className="rail-btn primary"
              disabled={busy}
              onClick={() => onSend(card.options?.[0] ? `Go with ${card.options[0].sku_id}` : "Show options")}
            >
              Continue with fastest
            </button>
          </div>
        </>
      )}

      {type === "dna" && (
        <>
          {card.reference_sku && (
            <p className="rail-sub">
              Based on worn frame <strong>{card.reference_sku}</strong>
              {card.nudge_labels?.length ? ` · ${card.nudge_labels.join(" + ")}` : ""}
            </p>
          )}
          <details className="rail-earlier-picks rail-dna-details" open={!collapseProducts}>
            {collapseProducts && (
              <summary>Earlier picks · {(card.top_10_skus ?? reply.top_10_skus ?? []).length} frames</summary>
            )}
          <div className="rail-dna-grid" role="list" aria-label="FrameDNA matches">
            {(card.top_10_skus ?? reply.top_10_skus ?? []).map((pick, idx) => (
              <button
                key={pick.sku_id}
                type="button"
                role="listitem"
                className={`rail-dna-item${selectedSku === pick.sku_id ? " is-active" : ""}`}
                onClick={() => selectSku(pick.sku_id)}
                title={pick.title ?? pick.sku_id}
              >
                <span className="rail-dna-thumb">
                  <img
                    src={pick.image ?? `/frames/${pick.sku_id}.webp`}
                    alt={pick.title ?? pick.sku_id}
                    loading="lazy"
                  />
                  {idx === 0 && <span className="rail-dna-top">Top</span>}
                </span>
                <span className="rail-dna-copy">
                  <span className="rail-dna-title">{pick.title ?? pick.sku_id}</span>
                  <span className="rail-dna-meta">
                    {pick.price_paise != null ? `₹${Math.round(pick.price_paise / 100).toLocaleString("en-IN")}` : ""}
                    {pick.match_pct != null ? ` · ${pick.match_pct}% match` : ""}
                  </span>
                  {pick.explanation && <span className="rail-dna-why">{pick.explanation}</span>}
                </span>
              </button>
            ))}
          </div>
          </details>
          {card.suggested_sku_id && (
            <div className="rail-actions">
              <button
                type="button"
                className="rail-btn primary"
                disabled={busy}
                onClick={() => onSend(`Check price and availability for ${card.suggested_sku_id}`)}
              >
                Check price &amp; availability
              </button>
            </div>
          )}
        </>
      )}

      {(type === "issue_escalation" || type === "security_blocked" || type === "optician_escalation") && (
        <p className="rail-sub">
          {card.reason ? String(card.reason).replace(/_/g, " ") : "This needs a quick review before I can continue."}
        </p>
      )}

      {type === "error" && (
        <p className="rail-sub">Nothing was ordered or charged. You can retry or adjust your message.</p>
      )}

      {!["options", "explore", "delivery", "clarify", "confirm", "order", "recover", "price_changed", "no_match", "basket_compare", "gold_advice", "offers", "eta_block", "dna", "issue_escalation", "security_blocked", "optician_escalation", "error"].includes(
        type
      ) &&
        card.options &&
        renderHistoryOptions(card.options)}
      {!["options", "explore", "delivery", "dna", "clarify", "confirm", "order", "recover", "price_changed", "no_match", "eta_block"].includes(type) &&
        card.alternatives &&
        renderHistoryOptions(card.alternatives)}
    </div>
  );
}

function Stages({ msg }: { msg: ChatMessage }) {
  const label = msg.stages?.length ? msg.stages[msg.stages.length - 1].label : "Thinking…";
  return (
    <div className="rail-skeleton" aria-live="polite">
      <div className="rail-sk-stage">
        <span className="rail-spinner" aria-hidden="true" />
        <span>{label || "Thinking…"}</span>
      </div>
      <div className="rail-sk-line w70" />
      <div className="rail-sk-line w45" />
    </div>
  );
}

function fmtRxNum(n: number): string {
  return `${n > 0 ? "+" : ""}${n.toFixed(2)}`;
}

function ContextSyncStrip({
  onRemoveFacet,
  busy,
}: {
  onRemoveFacet: (text: string) => void;
  busy: boolean;
}) {
  const { pincode, setPincode, rx, setRx, activeConstraints } = useSession();
  const [editing, setEditing] = useState<null | "pin" | "rx">(null);
  const [pinDraft, setPinDraft] = useState(/^\d{6}$/.test(pincode) ? pincode : "");
  const [pinErr, setPinErr] = useState("");
  const [rxDraft, setRxDraft] = useState({
    sph: String(rx.sph),
    cyl: String(rx.cyl),
    axis: String(rx.axis),
  });
  const [rxErr, setRxErr] = useState("");

  const constraints = Array.isArray(activeConstraints) ? activeConstraints : [];
  const constraintText = constraints
    .map((c) => c.text ?? (c.label && c.value ? `${c.label}: ${c.value}` : c.label ?? ""))
    .filter(Boolean)
    .join(" | ");
  const pinRaw = String(constraints.find((c) => c.key === "pincode")?.value ?? "");
  const pinFromText = constraintText.match(/\bPIN[:\s]+(\d{6})\b/i);
  const pinFromChat = /^\d{6}$/.test(pinRaw) ? pinRaw : pinFromText ? pinFromText[1] : "";
  const effectivePin = /^\d{6}$/.test(pincode) ? pincode : pinFromChat;
  const budgetPaise = Number(constraints.find((c) => c.key === "budget_paise")?.value ?? NaN);
  const budgetLabel = Number.isFinite(budgetPaise) && budgetPaise > 0
    ? `₹${Math.round(budgetPaise / 100).toLocaleString("en-IN")}`
    : "";
  const rxActive = rx.sph !== 0 || rx.cyl !== 0;
  const rxMode = String(constraints.find((c) => c.key === "rx_mode")?.value ?? "");
  const zeroPowerInChat =
    rxMode === "zero_power" ||
    constraints.some((c) => c.key === "zero_power" && /^(true|yes)$/i.test(String(c.value)));
  const rxFromChat = String(constraints.find((c) => c.key === "rx")?.value ?? "");
  const showRx = rxActive || zeroPowerInChat || !!rxFromChat;
  const rxSummary = rxActive
    ? `${fmtRxNum(rx.sph)} / ${fmtRxNum(rx.cyl)} × ${rx.axis}°`
    : "Plano";
  const rxLabel = rxActive ? rxSummary : rxFromChat || "Zero power";

  const open = (key: "pin" | "rx") => {
    setPinErr("");
    setRxErr("");
    if (editing === key) {
      setEditing(null);
      return;
    }
    if (key === "pin") setPinDraft(effectivePin);
    if (key === "rx") {
      setRxDraft({ sph: String(rx.sph), cyl: String(rx.cyl), axis: String(rx.axis) });
    }
    setEditing(key);
  };

  const chips = facetChips(activeConstraints);
  if (!effectivePin && !showRx && !editing && !budgetLabel && !chips.length) return null;

  return (
    <div className="rail-sync" aria-label="Saved order details">
      {(effectivePin || budgetLabel || showRx) && (
      <div className="rail-sync-row">
        {effectivePin && (
          <button
            type="button"
            className={`rail-sync-chip${editing === "pin" ? " editing" : ""}`}
            title="Edit delivery PIN"
            onClick={() => open("pin")}
          >
            <span className="rail-sync-k">PIN</span>
            <span className="rail-sync-v">{effectivePin}</span>
          </button>
        )}
        {budgetLabel && (
          <span className="rail-sync-chip" title={`Budget: ${budgetLabel}`}>
            <span className="rail-sync-k">Budget</span>
            <span className="rail-sync-v">{budgetLabel}</span>
          </span>
        )}
        {showRx && (
          <button
            type="button"
            className={`rail-sync-chip${editing === "rx" ? " editing" : ""}`}
            title={`Prescription: ${rxActive ? rxSummary : rxFromChat || rxLabel}`}
            onClick={() => open("rx")}
          >
            <span className="rail-sync-k">Rx</span>
            <span className="rail-sync-v">{rxLabel}</span>
          </button>
        )}
      </div>
      )}
      <FacetChipBar constraints={activeConstraints} onRemove={onRemoveFacet} busy={busy} />

      {editing === "pin" && (
        <div className="rail-sync-edit-wrap">
          <div className="rail-sync-edit">
            <input
              aria-label="Delivery PIN"
              inputMode="numeric"
              autoComplete="postal-code"
              maxLength={6}
              placeholder="6-digit PIN"
              value={pinDraft}
              onChange={(e) => {
                setPinDraft(e.target.value.replace(/\D/g, "").slice(0, 6));
                if (pinErr) setPinErr("");
              }}
              onKeyDown={(e) => {
                if (e.key === "Escape") setEditing(null);
                if (e.key === "Enter") {
                  if (!/^\d{6}$/.test(pinDraft)) {
                    setPinErr("Enter a 6-digit PIN.");
                    return;
                  }
                  setPincode(pinDraft);
                  setEditing(null);
                }
              }}
              aria-invalid={!!pinErr}
            />
            <button
              type="button"
              className="rail-btn primary"
              onClick={() => {
                if (!/^\d{6}$/.test(pinDraft)) {
                  setPinErr("Enter a 6-digit PIN.");
                  return;
                }
                setPincode(pinDraft);
                setEditing(null);
              }}
            >
              Save
            </button>
            <button type="button" className="rail-btn ghost" onClick={() => setEditing(null)}>
              Close
            </button>
          </div>
          {pinErr && (
            <p className="rail-inline-err" role="alert">
              {pinErr}
            </p>
          )}
        </div>
      )}

      {editing === "rx" && (
        <div className="rail-sync-edit-wrap">
          <div className="rail-sync-edit">
            <input
              aria-label="Sphere"
              inputMode="decimal"
              placeholder="SPH"
              value={rxDraft.sph}
              onChange={(e) => setRxDraft((p) => ({ ...p, sph: e.target.value }))}
            />
            <input
              aria-label="Cylinder"
              inputMode="decimal"
              placeholder="CYL"
              value={rxDraft.cyl}
              onChange={(e) => setRxDraft((p) => ({ ...p, cyl: e.target.value }))}
            />
            <input
              aria-label="Axis"
              inputMode="numeric"
              placeholder="AXIS"
              value={rxDraft.axis}
              onChange={(e) => setRxDraft((p) => ({ ...p, axis: e.target.value }))}
            />
            <button
              type="button"
              className="rail-btn primary"
              onClick={() => {
                const sph = Number(rxDraft.sph);
                const cyl = Number(rxDraft.cyl);
                const axis = Number(rxDraft.axis || "90");
                if (![sph, cyl, axis].every(Number.isFinite) || Math.abs(sph) > 20 || Math.abs(cyl) > 10) {
                  setRxErr("Use numbers like -1.00 SPH, -0.50 CYL, 90 AXIS.");
                  return;
                }
                setRx({ sph, cyl, axis: Math.round(axis) });
                setEditing(null);
              }}
            >
              Save
            </button>
          </div>
          <div className="rail-sync-edit">
            <button
              type="button"
              className="rail-btn outline"
              onClick={() => {
                setRx({ sph: 0, cyl: 0, axis: 90 });
                setEditing(null);
              }}
            >
              Zero power
            </button>
            <button type="button" className="rail-btn ghost" onClick={() => setEditing(null)}>
              Close
            </button>
            <span className="rail-sync-hint">Current: {rxSummary}</span>
          </div>
          {rxErr && (
            <p className="rail-inline-err" role="alert">
              {rxErr}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

export default function ChatRail() {
  const {
    messages,
    selectedSku,
    chatOpen,
    setChatOpen,
    prefill,
    setPrefill,
    resetSession,
    mirrorActive,
    sessionUsage,
    tuning,
  } = useSession();
  const open = chatOpen;
  const { busy, send, retry } = useChat();
  const voice = useVoice();
  const [draft, setDraft] = useState("");
  const [toolbarHost, setToolbarHost] = useState<HTMLElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);

  const toggleVoice = () => {
    if (voice.status === "idle" || voice.status === "error") void voice.start();
    else voice.stop();
  };

  useEffect(() => {
    if (
      mirrorActive &&
      typeof window !== "undefined" &&
      window.matchMedia("(min-width: 1024px)").matches
    ) {
      setChatOpen(true);
    }
  }, [mirrorActive, setChatOpen]);

  useEffect(() => {
    if (!mirrorActive || chatOpen) {
      setToolbarHost(null);
      return;
    }
    const find = () => document.getElementById("lm-picks-toolbar");
    const existing = find();
    if (existing) {
      setToolbarHost(existing);
      return;
    }
    const observer = new MutationObserver(() => {
      const el = find();
      if (el) {
        setToolbarHost(el);
        observer.disconnect();
      }
    });
    observer.observe(document.body, { childList: true, subtree: true });
    return () => observer.disconnect();
  }, [mirrorActive, chatOpen]);

  useEffect(() => {
    const el = listRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);

  useEffect(() => {
    if (prefill && prefill.trim()) {
      const text = prefill;
      setPrefill("");
      setChatOpen(true);
      void send(text);
    }
  }, [prefill, send, setPrefill, setChatOpen]);

  const submit = (text: string) => {
    const trimmed = text.trim();
    if (!trimmed) return;
    setDraft("");
    setChatOpen(true);
    void send(trimmed);
  };

  const collapse = () => setChatOpen(false);
  const startNewChat = () => {
    voice.stop();
    resetSession();
    setDraft("");
  };

  const voiceBar = voice.active || voice.error ? (
    <div
      className={`rail-voice-bar is-${voice.status}${voice.error && !voice.active ? " is-error" : ""}`}
      role="status"
      aria-live="polite"
      title={voice.active ? VOICE_LABELS[voice.status] : voice.error ?? undefined}
      aria-label={voice.active ? `Voice chat: ${VOICE_LABELS[voice.status]}` : voice.error ?? undefined}
    >
      <span className="rail-voice-eq" aria-hidden="true">
        <i />
        <i />
        <i />
        <i />
      </span>
      <span className="rail-voice-label">{voice.active ? VOICE_LABELS[voice.status] : voice.error}</span>
      {voice.active ? null : (
        <button type="button" className="rail-voice-end" onClick={() => void voice.start()}>
          Retry
        </button>
      )}
    </div>
  ) : null;

  const micButton = (
    <button
      type="button"
      className={`rail-mic-btn${voice.active ? " is-on" : ""}${voice.status === "speaking" ? " is-speaking" : ""}`}
      aria-label={voice.active ? "Stop voice chat" : "Start voice chat"}
      aria-pressed={voice.active}
      title={voice.active ? "Stop voice chat" : "Voice chat"}
      onClick={toggleVoice}
      disabled={voice.status === "connecting"}
    >
      <MicIcon />
    </button>
  );

  if (!mirrorActive) return null;

  let latestProductId: string | null = null;
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const cardType = messages[i].reply?.card?.type;
    if (cardType === "explore" || cardType === "options" || cardType === "dna") {
      latestProductId = messages[i].id;
      break;
    }
  }

  return (
    <div className={`cg-rail${open ? " is-open" : ""}`}>
      {!open &&
        toolbarHost &&
        createPortal(
          <div
            className={`cg-toolbar-row${tuning ? " has-tuning" : ""}${
              voice.error && !voice.active ? " has-voice-error" : ""
            }`}
          >
            {tuning && (
              <span className="tuning-pill toolbar-tuning" role="status" aria-live="polite">
                <i className="tuning-spin" aria-hidden="true" />
                Tuning picks
              </span>
            )}
            {voiceBar}
            <div className="cg-dock-actions">
              <button
                type="button"
                className="cg-history-btn"
                aria-expanded={false}
                aria-label="Open chat"
                onClick={() => setChatOpen(true)}
              >
                <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
                  <path d="M4 5h16M4 12h16M4 19h10" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                </svg>
                <span>Chat</span>
              </button>
              <button
                type="button"
                className="cg-new-btn"
                aria-label="Start a new chat and clear session memory"
                onClick={startNewChat}
              >
                <span aria-hidden="true">+</span> New Chat
              </button>
              <button
                type="button"
                className={`cg-voice-btn${voice.active ? " is-on" : ""}`}
                aria-label={voice.active ? "Stop voice chat" : "Start voice chat"}
                aria-pressed={voice.active}
                onClick={toggleVoice}
                disabled={voice.status === "connecting"}
              >
                <MicIcon />
                <span>{voice.active ? "End" : "Voice"}</span>
              </button>
            </div>
          </div>,
          toolbarHost,
        )}

      {!open && (
        <div className="cg-dock">
          <form
            className="rail-composer cg-spotlight"
            onSubmit={(e) => {
              e.preventDefault();
              submit(draft);
            }}
          >
            <textarea
              rows={1}
              placeholder="Thinner rims, under ₹2,000, by Friday"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  submit(draft);
                }
              }}
              aria-label="Message the ordering assistant"
            />
            {micButton}
            <button
              type="submit"
              className="cg-send"
              aria-label="Send message"
              disabled={busy || !draft.trim()}
            >
              <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">
                <path d="M5 12h13M13 6l6 6-6 6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </button>
          </form>
        </div>
      )}

      {open && (
        <section className="rail is-open cg-sheet" aria-label="Fast Shop ordering assistant">
          <button type="button" className="cg-handle" onClick={collapse} aria-label="Minimize chat">
            <span aria-hidden="true" />
          </button>
          <header className="rail-head">
            <div className="rail-head-copy">
              <span className="rail-eyebrow">Lenskart · Live Mirror</span>
              <h2>Fast Shop</h2>
            </div>
            <div className="rail-head-actions">
              <button
                type="button"
                className="rail-history-btn"
                aria-expanded={true}
                aria-label="Open chat"
                title="Chat"
                onClick={() => setChatOpen(true)}
              >
                <svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true">
                  <path d="M4 5h16M4 12h16M4 19h10" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                </svg>
                <span>Chat</span>
              </button>
              <button
                type="button"
                className="rail-icon-btn rail-new"
                title="New Chat"
                aria-label="Start a new chat and clear session memory"
                onClick={startNewChat}
              >
                + <span>New Chat</span>
              </button>
            </div>
          </header>

          <ContextSyncStrip onRemoveFacet={(text) => { void send(text); }} busy={busy} />
          {tuning && (
            <span className="tuning-pill rail-tuning" role="status" aria-live="polite">
              <i className="tuning-spin" aria-hidden="true" />
              Tuning picks
            </span>
          )}
          {voiceBar}

      <div className="rail-messages" ref={listRef} aria-live="polite">
        {messages.length === 0 && (
          <div className="rail-empty">
            <p className="rail-empty-title">Try a frame, then just say what you want.</p>
            <p className="rail-sub">
              I read the frame on your face, check live stock, Rx fit, offers and delivery before anything is charged.
            </p>
            <div className="rail-chips">
              {START_PROMPTS.map((p) => (
                <button type="button" className="rail-chip" key={p.label} onClick={() => submit(p.text)}>
                  {p.label}
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((m) => {
          if (m.role === "user") {
            return (
              <div className="rail-msg user" key={m.id}>
                <div className="rail-bubble">{m.text}</div>
              </div>
            );
          }
          return (
            <div className="rail-msg agent" key={m.id}>
              {m.pending && <Stages msg={m} />}
              {m.reply && (
                <MessageCard
                  reply={m.reply}
                  busy={busy}
                  onSend={submit}
                  collapseProducts={m.id !== latestProductId}
                  leadText={m.streaming ? m.text : undefined}
                  streaming={m.streaming}
                />
              )}
              {m.error && (
                <div className="rail-card rail-error-card" role="alert">
                  <strong>{m.error.title}</strong>
                  <p>{m.error.message}</p>
                  {m.error.code && <span className="rail-pill danger">{m.error.code}</span>}
                  {m.error.retryText && (
                    <div className="rail-actions">
                      <button type="button" className="rail-btn outline" disabled={busy} onClick={() => void retry(m)}>
                        Retry
                      </button>
                    </div>
                  )}
                </div>
              )}
              {m.reply?.llm && !m.pending && (
                <div className="rail-meta">
                  {m.reply.latency_ms != null && `${(m.reply.latency_ms / 1000).toFixed(1)}s`}
                  {m.reply.llm.calls != null && ` · ${m.reply.llm.calls} LLM call${m.reply.llm.calls === 1 ? "" : "s"}`}
                  {(() => {
                    const turnCost = Number(m.reply.llm?.cost_paise ?? 0) + Number(m.reply.voice?.cost_paise ?? 0);
                    return turnCost > 0 ? ` · ${paiseInr(turnCost)}` : "";
                  })()}
                  {m.reply.voice?.cost_paise ? " · voice" : ""}
                </div>
              )}
            </div>
          );
        })}
        {sessionUsage && (
          <div className="rail-usage" aria-label="Session cost">
            <span className="rail-usage-total">Session cost {paiseInr(sessionUsage.total_cost_paise)}</span>
            <span>{sessionUsage.llm_calls} LLM call{sessionUsage.llm_calls === 1 ? "" : "s"}</span>
            {sessionUsage.voice_requests > 0 && (
              <span>
                {sessionUsage.voice_requests} voice turn{sessionUsage.voice_requests === 1 ? "" : "s"} ·{" "}
                {paiseInr(sessionUsage.voice_cost_paise)} voice
              </span>
            )}
          </div>
        )}
      </div>

      <form
        className="rail-composer"
        onSubmit={(e) => {
          e.preventDefault();
          submit(draft);
        }}
      >
        <textarea
          rows={1}
          placeholder={selectedSku ? "Reply or change a constraint…" : "Ask for a frame, budget, PIN or Rx…"}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              submit(draft);
            }
          }}
          aria-label="Message the ordering assistant"
        />
        {micButton}
        <button
          type="submit"
          className="rail-btn primary rail-send-btn"
          disabled={busy || !draft.trim()}
          aria-label={busy ? "Sending message" : "Send message"}
        >
          {busy ? (
            <span className="rail-send-spinner" aria-hidden="true" />
          ) : (
            <svg className="rail-send-icon" viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
              <path d="M12 19V5M5.5 11.5 12 5l6.5 6.5" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          )}
          <span className="rail-send-label">{busy ? "Sending…" : "Send"}</span>
        </button>
      </form>
        </section>
      )}
    </div>
  );
}
