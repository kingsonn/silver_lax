import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import type { ActiveConstraint, ChatMessage, DnaPick, SessionUsage } from "../chat/types";
import { PLANO, type Rx } from "../tryon/face";
import type { AppearanceProfile } from "../tryon/recommend";

const STORAGE_KEY = "lenskart.fastshop.session.v1";

type StoredSession = {
  sessionId: string;
  messages: ChatMessage[];
  selectedSku: string | null;
  likedSkus: string[];
  pincode: string;
  rx: Rx;
  dnaPicks?: DnaPick[];
  activeConstraints?: ActiveConstraint[];
};

function newSessionId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === "x" ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

function emptyStored(): StoredSession {
  return {
    sessionId: newSessionId(),
    messages: [],
    selectedSku: null,
    likedSkus: [],
    pincode: "",
    rx: PLANO,
  };
}

function readStored(): StoredSession {
  if (typeof window === "undefined") {
    return emptyStored();
  }
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<StoredSession>;
      if (typeof parsed.sessionId === "string" && parsed.sessionId.length >= 8) {
        return {
          sessionId: parsed.sessionId,
          messages: Array.isArray(parsed.messages) ? parsed.messages : [],
          selectedSku: typeof parsed.selectedSku === "string" ? parsed.selectedSku : null,
          likedSkus: Array.isArray(parsed.likedSkus)
            ? parsed.likedSkus.filter((sku): sku is string => typeof sku === "string")
            : [],
          pincode: typeof parsed.pincode === "string" ? parsed.pincode : "",
          rx:
            parsed.rx && typeof parsed.rx === "object"
              ? { ...PLANO, ...parsed.rx }
              : PLANO,
          dnaPicks: Array.isArray(parsed.dnaPicks)
            ? parsed.dnaPicks.filter(
                (p): p is DnaPick =>
                  !!p && typeof p === "object" && typeof (p as DnaPick).sku_id === "string"
              )
            : [],
          activeConstraints: Array.isArray(parsed.activeConstraints)
            ? parsed.activeConstraints.filter(
                (c): c is ActiveConstraint => !!c && typeof c === "object"
              )
            : [],
        };
      }
    }
  } catch {
    // corrupted storage falls through to a fresh session
  }
  return emptyStored();
}

export function appearancePayload(profile: AppearanceProfile | null): Record<string, unknown> | null {
  if (!profile) return null;
  const out: Record<string, unknown> = {};
  if (profile.faceShape) out.face_shape = profile.faceShape;
  const skin = profile.skin;
  if (skin?.depth) {
    const map: Record<string, string> = {
      "very light": "Fair",
      light: "Fair",
      medium: "Medium",
      tan: "Wheatish",
      deep: "Dusky",
      rich: "Deep",
    };
    out.complexion = map[skin.depth] ?? skin.depth;
  }
  if (skin?.undertone) out.undertone = skin.undertone;
  if (typeof profile.faceWidthMm === "number") {
    out.face_width_mm = Math.round(profile.faceWidthMm);
    if (profile.faceWidthMm < 128) out.frame_size = "Narrow";
    else if (profile.faceWidthMm > 146) out.frame_size = "Wide";
    else out.frame_size = "Medium";
  }
  return Object.keys(out).length ? out : null;
}

export function mirrorRxPayload(rx: Rx | null): Record<string, number> | null {
  if (!rx) return null;
  const isPlano = Math.abs(rx.sph) < 0.01 && Math.abs(rx.cyl) < 0.01;
  if (isPlano) return null;
  return {
    od_sph: rx.sph,
    os_sph: rx.sph,
    od_cyl: rx.cyl,
    os_cyl: rx.cyl,
    od_axis: rx.axis,
    os_axis: rx.axis,
  };
}

export type SessionContextValue = {
  sessionId: string;
  setSessionId: (id: string) => void;
  selectedSku: string | null;
  setSelectedSku: (sku: string | null) => void;
  likedSkus: string[];
  toggleLikedSku: (sku: string) => void;
  appearanceProfile: AppearanceProfile | null;
  setAppearanceProfile: (profile: AppearanceProfile | null) => void;
  rankProfile: AppearanceProfile | null;
  setRankProfile: (profile: AppearanceProfile | null) => void;
  rx: Rx;
  setRx: (rx: Rx | ((prev: Rx) => Rx)) => void;
  pincode: string;
  setPincode: (pin: string) => void;
  activeConstraints: ActiveConstraint[];
  setActiveConstraints: (constraints: ActiveConstraint[]) => void;
  lastCard: ChatMessage["reply"] | null;
  setLastCard: (reply: ChatMessage["reply"] | null) => void;
  dnaPicks: DnaPick[];
  setDnaPicks: (picks: DnaPick[]) => void;
  messages: ChatMessage[];
  setMessages: (messages: ChatMessage[] | ((prev: ChatMessage[]) => ChatMessage[])) => void;
  sessionUsage: SessionUsage | null;
  setSessionUsage: (usage: SessionUsage | null) => void;
  syncContextToBackend: () => Promise<void>;
  resetSession: () => void;
  chatOpen: boolean;
  setChatOpen: (open: boolean) => void;
  prefill: string;
  setPrefill: (text: string) => void;
  mirrorActive: boolean;
  setMirrorActive: (active: boolean) => void;
  tuning: boolean;
  setTuning: (tuning: boolean) => void;
};

const SessionCtx = createContext<SessionContextValue | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const initial = useMemo(readStored, []);
  const [sessionId, setSessionId] = useState<string>(initial.sessionId);
  const [messages, setMessages] = useState<ChatMessage[]>(initial.messages);
  const [sessionUsage, setSessionUsage] = useState<SessionUsage | null>(null);
  const [selectedSku, setSelectedSku] = useState<string | null>(initial.selectedSku);
  const [likedSkus, setLikedSkus] = useState<string[]>(initial.likedSkus);
  const [appearanceProfile, setAppearanceProfile] = useState<AppearanceProfile | null>(null);
  const [rankProfile, setRankProfile] = useState<AppearanceProfile | null>(null);
  const [rx, setRxState] = useState<Rx>(initial.rx);
  const [pincode, setPincode] = useState(initial.pincode);
  const [activeConstraints, setActiveConstraints] = useState<ActiveConstraint[]>(
    initial.activeConstraints ?? []
  );
  const [lastCard, setLastCard] = useState<ChatMessage["reply"] | null>(null);
  const [dnaPicks, setDnaPicks] = useState<DnaPick[]>(initial.dnaPicks ?? []);
  const [chatOpen, setChatOpen] = useState(false);
  const [prefill, setPrefill] = useState("");
  const [mirrorActive, setMirrorActive] = useState(false);
  const [tuning, setTuning] = useState(false);

  const valueRef = useRef({
    sessionId,
    selectedSku,
    appearanceProfile,
    rx,
    pincode,
  });
  valueRef.current = { sessionId, selectedSku, appearanceProfile, rx, pincode };

  useEffect(() => {
    try {
      const payload: StoredSession = {
        sessionId,
        messages: messages.slice(-60),
        selectedSku,
        likedSkus,
        pincode,
        rx,
        dnaPicks,
        activeConstraints,
      };
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
    } catch {
      // storage full or disabled: session still lives in memory
    }
  }, [sessionId, messages, selectedSku, likedSkus, pincode, rx, dnaPicks, activeConstraints]);

  const setRx = useCallback((next: Rx | ((prev: Rx) => Rx)) => {
    setRxState((prev) => (typeof next === "function" ? (next as (p: Rx) => Rx)(prev) : next));
  }, []);

  const toggleLikedSku = useCallback((sku: string) => {
    setLikedSkus((prev) =>
      prev.includes(sku) ? prev.filter((id) => id !== sku) : [...prev, sku]
    );
  }, []);

  const syncContextToBackend = useCallback(async () => {
    const cur = valueRef.current;
    if (!cur.sessionId) return;
    const appearance = appearancePayload(cur.appearanceProfile);
    const mirrorRx = mirrorRxPayload(cur.rx);
    const body: Record<string, unknown> = {};
    if (cur.selectedSku) body.selected_sku = cur.selectedSku;
    if (appearance) body.appearance = appearance;
    if (mirrorRx) body.mirror_rx = mirrorRx;
    if (/^\d{6}$/.test(cur.pincode)) body.pincode = cur.pincode;
    if (!Object.keys(body).length) return;
    try {
      await fetch(`/api/sessions/${encodeURIComponent(cur.sessionId)}/context`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch {
      // the next chat turn resends context anyway; a failed sync is not fatal
    }
  }, []);

  // Mirror -> backend: keep the session row warm whenever the user changes frame/face/Rx.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      void syncContextToBackend();
    }, 250);
    return () => window.clearTimeout(timer);
  }, [selectedSku, appearanceProfile, rx, pincode, syncContextToBackend]);

  // Restore the session's accumulated LLM + voice cost after a reload.
  useEffect(() => {
    let cancelled = false;
    setSessionUsage(null);
    if (!sessionId) return;
    fetch(`/api/sessions/${encodeURIComponent(sessionId)}/usage`)
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (!cancelled && data && typeof data.total_cost_paise === "number") {
          setSessionUsage(data as SessionUsage);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [sessionId]);

  const resetSession = useCallback(() => {
    const id = newSessionId();
    setSessionId(id);
    setMessages([]);
    setSessionUsage(null);
    setLastCard(null);
    setDnaPicks([]);
    setActiveConstraints([]);
    setPincode("");
    setSelectedSku(null);
    setRxState(PLANO);
    setLikedSkus([]);
    setTuning(false);
    setPrefill("");
    try {
      window.localStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({
          sessionId: id,
          messages: [],
          selectedSku: null,
          likedSkus: [],
          pincode: "",
          rx: PLANO,
          dnaPicks: [],
          activeConstraints: [],
        } satisfies StoredSession)
      );
    } catch {
      // storage unavailable: fresh in-memory session is already active
    }
  }, []);

  const value = useMemo<SessionContextValue>(
    () => ({
      sessionId,
      setSessionId,
      selectedSku,
      setSelectedSku,
      likedSkus,
      toggleLikedSku,
      appearanceProfile,
      setAppearanceProfile,
      rankProfile,
      setRankProfile,
      rx,
      setRx,
      pincode,
      setPincode,
      activeConstraints,
      setActiveConstraints,
      lastCard,
      setLastCard,
      dnaPicks,
      setDnaPicks,
      messages,
      setMessages,
      sessionUsage,
      setSessionUsage,
      syncContextToBackend,
      resetSession,
      chatOpen,
      setChatOpen,
      prefill,
      setPrefill,
      mirrorActive,
      setMirrorActive,
      tuning,
      setTuning,
    }),
    [
      sessionId,
      selectedSku,
      likedSkus,
      toggleLikedSku,
      appearanceProfile,
      rankProfile,
      rx,
      setRx,
      pincode,
      activeConstraints,
      lastCard,
      dnaPicks,
      messages,
      sessionUsage,
      syncContextToBackend,
      resetSession,
      chatOpen,
      prefill,
      mirrorActive,
      tuning,
    ]
  );

  return <SessionCtx.Provider value={value}>{children}</SessionCtx.Provider>;
}

export function useSession(): SessionContextValue {
  const ctx = useContext(SessionCtx);
  if (!ctx) throw new Error("useSession must be used inside <SessionProvider>");
  return ctx;
}
