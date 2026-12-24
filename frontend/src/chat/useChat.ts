import { useCallback, useRef, useState } from "react";
import { appearancePayload, mirrorRxPayload, useSession } from "../session/SessionState";
import type { AgentReply, ChatMessage, StageEvent } from "./types";
import { decideMirrorSync, initialMirrorSync, type MirrorSyncState } from "./pickSync";

function msgId(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function normalizeConstraints(raw: unknown): NonNullable<AgentReply["active_constraints"]> {
  if (Array.isArray(raw)) return raw as NonNullable<AgentReply["active_constraints"]>;
  if (raw && typeof raw === "object") {
    return Object.entries(raw as Record<string, unknown>)
      .filter(([, v]) => v !== null && v !== undefined && v !== false && v !== "")
      .map(([key, value]) => {
        if (key === "budget_paise") {
          const paise = Number(value);
          const rupees = Number.isFinite(paise) ? Math.round(paise / 100) : null;
          const textValue = rupees !== null ? `₹${rupees.toLocaleString("en-IN")}` : String(value);
          return { key, label: "Budget", value: String(value), text: `Budget: ${textValue}` };
        }
        const label = key.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
        const textValue = typeof value === "boolean"
          ? (value ? "Yes" : "No")
          : Array.isArray(value)
            ? value.join(", ")
            : String(value);
        return { key, label, value: textValue, text: `${label}: ${textValue}` };
      });
  }
  return [];
}

type SSEEvent =
  | { type: "stage"; stage?: string; label?: string; t?: number }
  | { type: "text"; delta?: string }
  | {
      type: "card";
      payload: AgentReply;
      active_constraints?: AgentReply["active_constraints"];
      suggested_sku_id?: string | null;
    }
  | { type: "done"; latency_ms?: number; session_id?: string }
  | { type: "error"; message?: string };

function parseBlock(block: string): SSEEvent | null {
  const data = block
    .split("\n")
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).trimStart())
    .join("\n");
  if (!data) return null;
  try {
    return JSON.parse(data) as SSEEvent;
  } catch {
    return null;
  }
}

export type UseChat = {
  busy: boolean;
  send: (text: string) => Promise<void>;
  retry: (message: ChatMessage) => Promise<void>;
};

export function useChat(): UseChat {
  const {
    sessionId,
    setSessionId,
    selectedSku,
    setSelectedSku,
    appearanceProfile,
    rx,
    pincode,
    setPincode,
    setMessages,
    setLastCard,
    setDnaPicks,
    dnaPicks,
    activeConstraints,
    setActiveConstraints,
    setSessionUsage,
  } = useSession();
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const queueRef = useRef<string[]>([]);
  const runTurnRef = useRef<(text: string) => Promise<void>>(async () => {});
  const mirrorSyncRef = useRef<MirrorSyncState>(initialMirrorSync(activeConstraints, dnaPicks));
  const constraintsRef = useRef<unknown>(activeConstraints);
  const sessionRef = useRef(sessionId);
  sessionRef.current = sessionId;
  const contextRef = useRef({
    selectedSku,
    appearanceProfile,
    rx,
    pincode,
  });
  contextRef.current = { selectedSku, appearanceProfile, rx, pincode };

  const runTurn = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed || busyRef.current) return;
      busyRef.current = true;
      setBusy(true);

      const userMsg: ChatMessage = {
        id: msgId("u"),
        role: "user",
        text: trimmed,
        createdAt: Date.now(),
      };
      const agentId = msgId("a");
      const pendingMsg: ChatMessage = {
        id: agentId,
        role: "agent",
        text: "",
        pending: true,
        stages: [],
        createdAt: Date.now(),
      };
      setMessages((prev) => [...prev, userMsg, pendingMsg]);

      const patchAgent = (patch: (m: ChatMessage) => ChatMessage) => {
        setMessages((prev) => prev.map((m) => (m.id === agentId ? patch(m) : m)));
      };

      const cur = contextRef.current;
      const body = {
        message: trimmed,
        session_id: sessionRef.current,
        context: {
          selected_sku: cur.selectedSku ?? null,
          appearance: appearancePayload(cur.appearanceProfile),
          mirror_rx: mirrorRxPayload(cur.rx),
          pincode: /^\d{6}$/.test(cur.pincode) ? cur.pincode : null,
        },
      };

      let sawCard = false;
      let streamTarget = "";
      let streamShown = "";
      let revealFrame: number | null = null;
      let revealLast = 0;
      const reduceMotion =
        typeof window !== "undefined" &&
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;

      const stopReveal = () => {
        if (revealFrame != null) {
          cancelAnimationFrame(revealFrame);
          revealFrame = null;
        }
      };

      const revealTick = (ts: number) => {
        revealFrame = null;
        if (streamShown.length >= streamTarget.length) {
          patchAgent((m) => (m.streaming ? { ...m, streaming: false } : m));
          return;
        }
        if (!revealLast) revealLast = ts;
        const dt = Math.min(0.12, Math.max(0, (ts - revealLast) / 1000));
        revealLast = ts;
        if (reduceMotion) {
          streamShown = streamTarget;
        } else {
          const cps = Math.max(110, streamTarget.length / 1.4);
          const step = Math.max(1, Math.round(dt * cps));
          streamShown = streamTarget.slice(
            0,
            Math.min(streamTarget.length, streamShown.length + step)
          );
        }
        const stillTyping = streamShown.length < streamTarget.length;
        patchAgent((m) => ({ ...m, text: streamShown, streaming: stillTyping }));
        if (stillTyping) {
          revealFrame = requestAnimationFrame(revealTick);
        }
      };

      const pumpReveal = () => {
        if (reduceMotion) {
          streamShown = streamTarget;
          patchAgent((m) => ({ ...m, text: streamShown, streaming: false }));
          return;
        }
        if (revealFrame == null && streamShown.length < streamTarget.length) {
          revealLast = 0;
          revealFrame = requestAnimationFrame(revealTick);
        }
      };

      const appendStreamText = (delta: string) => {
        if (!delta) return;
        streamTarget += delta;
        patchAgent((m) => ({
          ...m,
          text: streamShown,
          streaming: streamShown.length < streamTarget.length,
        }));
        pumpReveal();
      };

      try {
        const resp = await fetch("/chat/stream", {
          method: "POST",
          headers: { "content-type": "application/json", accept: "text/event-stream" },
          body: JSON.stringify(body),
        });

        if (!resp.ok) {
          let code = String(resp.status);
          let message = `The server answered ${resp.status}. Nothing was ordered or charged.`;
          try {
            const errBody = (await resp.json()) as {
              error?: { code?: string; message?: string };
              detail?: string;
            };
            if (errBody.error?.code) code = errBody.error.code;
            if (errBody.error?.message) message = errBody.error.message;
            else if (typeof errBody.detail === "string") message = errBody.detail;
          } catch {
            // non-JSON error body
          }
          const throttled = resp.status === 429;
          patchAgent((m) => ({
            ...m,
            pending: false,
            error: {
              title: throttled ? "Slow down for a moment" : "The request did not complete",
              message,
              code,
              retryText: trimmed,
            },
          }));
          return;
        }

        const reader = resp.body?.getReader();
        if (!reader) throw new Error("Streaming is not supported by this browser.");
        const decoder = new TextDecoder();
        let buffer = "";
        let finished = false;

        const handleEvent = (ev: SSEEvent) => {
          if (ev.type === "stage") {
            const stage: StageEvent = { stage: ev.stage, label: ev.label, t: ev.t };
            patchAgent((m) => ({ ...m, stages: [...(m.stages ?? []), stage] }));
          } else if (ev.type === "text") {
            appendStreamText(ev.delta ?? "");
          } else if (ev.type === "card") {
            sawCard = true;
            const payload = ev.payload ?? {};
            if (payload.session_id && payload.session_id !== sessionRef.current) {
              sessionRef.current = payload.session_id;
              setSessionId(payload.session_id);
            }
            const rawConstraints = payload.active_constraints ?? ev.active_constraints;
            if (rawConstraints !== undefined) {
              const normalized = normalizeConstraints(rawConstraints);
              constraintsRef.current = normalized;
              setActiveConstraints(normalized);
            }
            if (payload.card?.pincode && /^\d{6}$/.test(String(payload.card.pincode))) {
              setPincode(String(payload.card.pincode));
            }
            const cardPicks = payload.top_10_skus ?? payload.card?.top_10_skus ?? [];
            const pickIds = Array.isArray(cardPicks)
              ? cardPicks
                  .map((p) => p?.sku_id)
                  .filter((id): id is string => typeof id === "string" && id.length > 0)
              : [];
            const sync = decideMirrorSync(mirrorSyncRef.current, {
              type: payload.type,
              cardType: payload.card?.type,
              topSkus: pickIds,
              activeConstraints: constraintsRef.current,
            });
            mirrorSyncRef.current = sync.state;
            if (sync.adoptPicks && Array.isArray(cardPicks) && cardPicks.length) {
              setDnaPicks(cardPicks);
              const topSku = cardPicks[0]?.sku_id;
              if (topSku && topSku !== contextRef.current.selectedSku) {
                contextRef.current = { ...contextRef.current, selectedSku: topSku };
                setSelectedSku(topSku);
              }
            }
            if (payload.usage) setSessionUsage(payload.usage);
            setLastCard(payload);
            const lead = String(
              payload.card?.question ?? payload.card?.summary ?? payload.message ?? ""
            );
            if (lead && lead !== streamTarget) {
              if (reduceMotion || lead.startsWith(streamShown)) {
                streamTarget = lead;
                if (reduceMotion) streamShown = lead;
              } else {
                streamTarget = lead;
                streamShown = "";
              }
            }
            const streaming = streamShown.length < streamTarget.length;
            patchAgent((m) => ({
              ...m,
              pending: false,
              reply: payload,
              text: streamShown,
              streaming,
            }));
            if (streaming) pumpReveal();
          } else if (ev.type === "done") {
            finished = true;
            if (ev.session_id && ev.session_id !== sessionRef.current) {
              sessionRef.current = ev.session_id;
              setSessionId(ev.session_id);
            }
          } else if (ev.type === "error") {
            finished = true;
            stopReveal();
            patchAgent((m) => ({
              ...m,
              pending: false,
              streaming: false,
              error: {
                title: "The request did not complete",
                message: ev.message || "Something went wrong. Nothing was ordered or charged.",
                retryText: trimmed,
              },
            }));
          }
        };

        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let idx: number;
          while ((idx = buffer.indexOf("\n\n")) >= 0) {
            const block = buffer.slice(0, idx);
            buffer = buffer.slice(idx + 2);
            const ev = parseBlock(block);
            if (ev) handleEvent(ev);
          }
        }
        if (buffer.trim()) {
          const ev = parseBlock(buffer);
          if (ev) handleEvent(ev);
        }
        if (!sawCard && !finished) {
          patchAgent((m) =>
            m.reply || m.error
              ? m
              : {
                  ...m,
                  pending: false,
                  error: {
                    title: "No reply arrived",
                    message: "The connection closed before the agent answered. Nothing was ordered or charged.",
                    retryText: trimmed,
                  },
                }
          );
        }
      } catch (e) {
        stopReveal();
        patchAgent((m) => ({
          ...m,
          pending: false,
          streaming: false,
          error: {
            title: "Connection problem",
            message:
              e instanceof Error
                ? e.message
                : "Could not reach the ordering service. Nothing was ordered or charged.",
            retryText: trimmed,
          },
        }));
      } finally {
        busyRef.current = false;
        setBusy(false);
        const next = queueRef.current.shift();
        if (next) void runTurnRef.current(next);
      }
    },
    [setActiveConstraints, setDnaPicks, setLastCard, setMessages, setPincode, setSelectedSku, setSessionId, setSessionUsage]
  );
  runTurnRef.current = runTurn;

  const send = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed) return;
      if (busyRef.current) {
        queueRef.current.push(trimmed);
        return;
      }
      await runTurn(trimmed);
    },
    [runTurn]
  );

  const retry = useCallback(
    async (message: ChatMessage) => {
      const text = message.error?.retryText;
      if (!text) return;
      setMessages((prev) => prev.filter((m) => m.id !== message.id));
      await runTurn(text);
    },
    [runTurn, setMessages]
  );

  return { busy, send, retry };
}
