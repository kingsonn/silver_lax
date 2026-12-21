import { useCallback, useEffect, useRef, useState } from "react";
import { appearancePayload, mirrorRxPayload, useSession } from "../session/SessionState";
import type { ActiveConstraint, AgentReply, ChatMessage, SessionUsage, StageEvent } from "./types";
import { VoiceClient, type VoiceEvent, type VoiceFailure } from "./voiceClient";

export type VoiceStatus = "idle" | "connecting" | "listening" | "thinking" | "speaking" | "error";

export type VoiceController = {
  status: VoiceStatus;
  error: string | null;
  active: boolean;
  start: () => Promise<void>;
  stop: () => void;
};

let idSeq = 0;
function nextId(prefix: string): string {
  idSeq += 1;
  return `${prefix}-${Date.now().toString(36)}-${idSeq}`;
}

export function useVoice(): VoiceController {
  const {
    sessionId,
    setSessionId,
    selectedSku,
    setSelectedSku,
    appearanceProfile,
    rx,
    pincode,
    setPincode,
    setActiveConstraints,
    setLastCard,
    setDnaPicks,
    setMessages,
    setSessionUsage,
  } = useSession();
  const [status, setStatus] = useState<VoiceStatus>("idle");
  const [error, setError] = useState<string | null>(null);

  const sessionRef = useRef(sessionId);
  sessionRef.current = sessionId;
  const contextRef = useRef({ selectedSku, appearanceProfile, rx, pincode });
  contextRef.current = { selectedSku, appearanceProfile, rx, pincode };
  const clientRef = useRef<VoiceClient | null>(null);
  const activeRef = useRef(false);
  const agentMsgIdRef = useRef<string | null>(null);
  const lastBotTurnRef = useRef<number>(-1);
  const replyTimerRef = useRef(0);

  const buildContext = useCallback(() => {
    const cur = contextRef.current;
    return {
      selected_sku: cur.selectedSku ?? null,
      appearance: appearancePayload(cur.appearanceProfile),
      mirror_rx: mirrorRxPayload(cur.rx),
      pincode: /^\d{6}$/.test(cur.pincode) ? cur.pincode : null,
    };
  }, []);

  const patchVoiceMessage = useCallback((id: string, patch: (m: ChatMessage) => ChatMessage) => {
    setMessages((prev) => prev.map((m) => (m.id === id ? patch(m) : m)));
  }, [setMessages]);

  const handleEventRef = useRef<(ev: VoiceEvent) => void>(() => {});
  handleEventRef.current = (ev: VoiceEvent) => {
    const client = clientRef.current;
    if (ev.type === "ready") {
      if (activeRef.current) setStatus("listening");
    } else if (ev.type === "session") {
      if (ev.session_id && ev.session_id !== sessionRef.current) {
        sessionRef.current = ev.session_id;
        setSessionId(ev.session_id);
      }
    } else if (ev.type === "transcript") {
      const text = (ev.text || "").trim();
      if (!text) return;
      client?.playTing("user");
      const agentId = nextId("a");
      agentMsgIdRef.current = agentId;
      lastBotTurnRef.current = -1;
      setMessages((prev) => [
        ...prev,
        { id: nextId("u"), role: "user", text, createdAt: Date.now() },
        { id: agentId, role: "agent", text: "", pending: true, stages: [], createdAt: Date.now() },
      ]);
      setStatus("thinking");
    } else if (ev.type === "stage") {
      const id = agentMsgIdRef.current;
      if (!id) return;
      const stage: StageEvent = { stage: "voice", label: ev.label, t: Date.now() };
      patchVoiceMessage(id, (m) => ({ ...m, stages: [...(m.stages ?? []), stage] }));
    } else if (ev.type === "thinking") {
      const id = agentMsgIdRef.current;
      if (!id) return;
      const stage: StageEvent = { stage: "voice_thinking", label: ev.text, t: Date.now() };
      patchVoiceMessage(id, (m) => ({ ...m, stages: [...(m.stages ?? []), stage] }));
    } else if (ev.type === "card") {
      const payload = ev.payload as unknown as AgentReply;
      const id = agentMsgIdRef.current;
      if (payload.session_id && payload.session_id !== sessionRef.current) {
        sessionRef.current = payload.session_id;
        setSessionId(payload.session_id);
      }
      if (payload.active_constraints !== undefined) {
        setActiveConstraints((payload.active_constraints ?? []) as ActiveConstraint[]);
      }
      const cardObj = payload.card as { pincode?: string; top_10_skus?: unknown } | undefined;
      if (cardObj?.pincode && /^\d{6}$/.test(String(cardObj.pincode))) {
        setPincode(String(cardObj.pincode));
      }
      const picks = (payload as unknown as { top_10_skus?: unknown }).top_10_skus ?? cardObj?.top_10_skus;
      if (Array.isArray(picks) && picks.length) {
        setDnaPicks(picks as never);
        const topSku = (picks[0] as { sku_id?: string } | undefined)?.sku_id;
        if (topSku && topSku !== contextRef.current.selectedSku) {
          contextRef.current = { ...contextRef.current, selectedSku: topSku };
          setSelectedSku(topSku);
        }
      }
      if (payload.usage) setSessionUsage(payload.usage);
      setLastCard(payload);
      if (id) {
        patchVoiceMessage(id, (m) => ({
          ...m,
          pending: false,
          reply: payload,
          text: payload.message ?? "",
        }));
      }
      window.clearTimeout(replyTimerRef.current);
      replyTimerRef.current = window.setTimeout(() => {
        setStatus((s) => (s === "thinking" ? "listening" : s));
      }, 3500);
    } else if (ev.type === "bot_start") {
      window.clearTimeout(replyTimerRef.current);
      const turn = ev.turn ?? -2;
      if (turn !== lastBotTurnRef.current) {
        lastBotTurnRef.current = turn;
        client?.playTing("bot");
      }
      if (activeRef.current) setStatus("speaking");
    } else if (ev.type === "bot_stop") {
      client?.stopPlayback();
      if (activeRef.current) setStatus("listening");
    } else if (ev.type === "bot_done") {
      setStatus((s) => (s === "speaking" ? "listening" : s));
    } else if (ev.type === "user_speech_start") {
      if (client?.isPlaying) {
        client.stopPlayback();
        setStatus("listening");
      }
    } else if (ev.type === "usage") {
      const sess = ev.session as unknown as SessionUsage | undefined;
      if (sess && typeof sess.total_cost_paise === "number") setSessionUsage(sess);
      const id = agentMsgIdRef.current;
      if (id) {
        patchVoiceMessage(id, (m) => {
          if (!m.reply) return m;
          return {
            ...m,
            reply: {
              ...m.reply,
              voice: {
                cost_paise: Math.round(Number(ev.turn_voice_paise ?? 0)),
                stt_paise: Number(ev.turn_stt_paise ?? 0),
                tts_paise: Number(ev.turn_tts_paise ?? 0),
                stt_seconds: Number(ev.turn_stt_seconds ?? 0),
                tts_chars: Number(ev.turn_tts_chars ?? 0),
              },
              usage: sess ?? m.reply.usage,
            },
          };
        });
      }
    } else if (ev.type === "voice_error") {
      if (ev.fatal) setError(ev.message || "Voice audio stopped unexpectedly.");
    } else if (ev.type === "error") {
      setError(ev.message || "Voice ran into a problem.");
    } else if (ev.type === "closed") {
      if (activeRef.current) {
        activeRef.current = false;
        clientRef.current = null;
        client?.stop();
        setStatus("error");
        setError("Voice connection dropped. Tap the mic to reconnect.");
      }
    }
  };

  useEffect(() => {
    if (!activeRef.current) return;
    clientRef.current?.updateContext(buildContext());
  }, [selectedSku, appearanceProfile, rx, pincode, buildContext]);

  const stop = useCallback(() => {
    activeRef.current = false;
    window.clearTimeout(replyTimerRef.current);
    const client = clientRef.current;
    clientRef.current = null;
    client?.stop();
    agentMsgIdRef.current = null;
    setStatus("idle");
    setError(null);
  }, []);

  const start = useCallback(async () => {
    if (activeRef.current || clientRef.current) return;
    setError(null);
    setStatus("connecting");
    const client = new VoiceClient({
      onEvent: (ev) => handleEventRef.current(ev),
      onLocalBarge: () => setStatus("listening"),
    });
    clientRef.current = client;
    activeRef.current = true;
    try {
      await client.start(sessionRef.current, buildContext());
      if (clientRef.current !== client) {
        client.stop();
        return;
      }
      setStatus("listening");
    } catch (err) {
      const failure = err as VoiceFailure;
      client.stop();
      if (clientRef.current === client) clientRef.current = null;
      activeRef.current = false;
      setError(failure?.message || "Could not start voice chat.");
      setStatus("error");
    }
  }, [buildContext]);

  useEffect(() => () => {
    activeRef.current = false;
    const client = clientRef.current;
    clientRef.current = null;
    client?.stop();
  }, []);

  return { status, error, active: status !== "idle" && status !== "error", start, stop };
}
