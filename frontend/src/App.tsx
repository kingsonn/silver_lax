import { useEffect } from "react";
import TryOn from "./tryon/TryOn";
import ChatRail from "./chat/ChatRail";
import { SessionProvider, useSession } from "./session/SessionState";

type FastShopWindow = Window & { openFastShop?: (prefill?: string) => void };

function Workspace() {
  const { setChatOpen, setPrefill, mirrorActive } = useSession();

  useEffect(() => {
    const w = window as FastShopWindow;
    const handler = (prefill?: string) => {
      setChatOpen(true);
      if (prefill && prefill.trim()) setPrefill(prefill);
    };
    w.openFastShop = handler;
    return () => {
      if (w.openFastShop === handler) delete w.openFastShop;
    };
  }, [setChatOpen, setPrefill]);

  return (
    <div className={`tryon-app lm-shell ${mirrorActive ? "is-live" : "is-landing"}`}>
      <TryOn />
      <ChatRail />
    </div>
  );
}

export default function App() {
  return (
    <SessionProvider>
      <Workspace />
    </SessionProvider>
  );
}
