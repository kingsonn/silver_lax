// Browser voice transport for the Pipecat + Sarvam voice agent.
// Mic audio is captured at 16 kHz mono PCM16 in 60 ms chunks via AudioWorklet,
// streamed over a same-origin WebSocket (wss on https, so it works on phones),
// and synthesized speech is scheduled from the same socket.

export type VoiceEvent =
  | { type: "ready"; session_id?: string; sample_rate?: number; voice?: string }
  | { type: "transcript"; text: string; source?: "voice" | "text"; turn?: number }
  | { type: "stage"; label: string; turn?: number }
  | { type: "thinking"; text: string; turn?: number }
  | { type: "card"; payload: Record<string, unknown>; speak?: string; turn?: number; latency_ms?: number }
  | { type: "session"; session_id: string }
  | { type: "bot_start"; first_audio_ms?: number; turn?: number }
  | { type: "bot_done"; turn?: number }
  | { type: "bot_stop"; reason?: string }
  | { type: "user_speech_start" }
  | { type: "user_speech_stop" }
  | { type: "usage"; turn?: number; session?: Record<string, unknown>; [k: string]: unknown }
  | { type: "error"; message?: string; code?: string }
  | { type: "voice_error"; message?: string; fatal?: boolean }
  | { type: "closed" };

export type VoiceFailure = { code: string; message: string };

const WORKLET_SRC = `
class PcmCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.target = 16000;
    this.ratio = sampleRate / this.target;
    this.phase = 0;
    this.acc = 0;
    this.count = 0;
    this.buf = [];
    this.chunk = 960;
  }
  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0]) return true;
    const ch = input[0];
    for (let i = 0; i < ch.length; i++) {
      this.acc += ch[i];
      this.count++;
      this.phase += 1;
      if (this.phase >= this.ratio) {
        this.phase -= this.ratio;
        this.buf.push(this.acc / this.count);
        this.acc = 0;
        this.count = 0;
      }
    }
    while (this.buf.length >= this.chunk) {
      const out = this.buf.splice(0, this.chunk);
      const pcm = new Int16Array(out.length);
      let sum = 0;
      for (let i = 0; i < out.length; i++) {
        const s = Math.max(-1, Math.min(1, out[i]));
        sum += s * s;
        pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
      }
      const rms = Math.sqrt(sum / out.length);
      this.port.postMessage({ pcm: pcm.buffer, rms }, [pcm.buffer]);
    }
    return true;
  }
}
registerProcessor("pcm-capture", PcmCapture);
`;

type Handlers = {
  onEvent: (ev: VoiceEvent) => void;
  onLocalBarge?: () => void;
};

function wsUrl(sessionId: string): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}/ws/voice?session_id=${encodeURIComponent(sessionId)}`;
}

export class VoiceClient {
  private ws: WebSocket | null = null;
  private stream: MediaStream | null = null;
  private micCtx: AudioContext | null = null;
  private playCtx: AudioContext | null = null;
  private worklet: AudioWorkletNode | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private sources = new Set<AudioBufferSourceNode>();
  private playHead = 0;
  private playing = false;
  private drainTimer = 0;
  private loudFrames = 0;
  private lastBargeAt = 0;
  private handlers: Handlers;
  private stopped = false;

  constructor(handlers: Handlers) {
    this.handlers = handlers;
  }

  setHandlers(handlers: Handlers) {
    this.handlers = handlers;
  }

  private emit(ev: VoiceEvent) {
    this.handlers.onEvent(ev);
  }

  get isPlaying(): boolean {
    return this.playing;
  }

  async start(sessionId: string, context: Record<string, unknown>): Promise<void> {
    this.stopped = false;
    if (!navigator.mediaDevices?.getUserMedia) {
      throw { code: "NO_MIC_SUPPORT", message: "This browser does not support microphone access." } as VoiceFailure;
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
    } catch (err) {
      const name = (err as { name?: string })?.name || "";
      if (name === "NotAllowedError" || name === "SecurityError") {
        throw { code: "MIC_DENIED", message: "Microphone permission was blocked. Allow it in your browser and try again." } as VoiceFailure;
      }
      if (name === "NotFoundError") {
        throw { code: "NO_MIC", message: "No microphone was found on this device." } as VoiceFailure;
      }
      throw { code: "MIC_ERROR", message: "Could not start the microphone." } as VoiceFailure;
    }
    this.stream = stream;
    try {
      const AC = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      this.micCtx = new AC();
      this.playCtx = new AC();
      await this.micCtx.resume().catch(() => {});
      await this.playCtx.resume().catch(() => {});
      const blobUrl = URL.createObjectURL(new Blob([WORKLET_SRC], { type: "application/javascript" }));
      try {
        await this.micCtx.audioWorklet.addModule(blobUrl);
      } finally {
        URL.revokeObjectURL(blobUrl);
      }
      this.source = this.micCtx.createMediaStreamSource(stream);
      this.worklet = new AudioWorkletNode(this.micCtx, "pcm-capture");
      const mute = this.micCtx.createGain();
      mute.gain.value = 0;
      this.source.connect(this.worklet);
      this.worklet.connect(mute);
      mute.connect(this.micCtx.destination);
      this.worklet.port.onmessage = (e: MessageEvent<{ pcm: ArrayBuffer; rms: number }>) => {
        this.onMicFrame(e.data.pcm, e.data.rms);
      };
    } catch (err) {
      this.cleanupAudio();
      throw { code: "AUDIO_INIT", message: "Audio capture could not start on this device." } as VoiceFailure;
    }

    await new Promise<void>((resolve, reject) => {
      let settled = false;
      let ws: WebSocket;
      try {
        ws = new WebSocket(wsUrl(sessionId));
      } catch {
        reject({ code: "WS_ERROR", message: "Could not open the voice connection." } as VoiceFailure);
        return;
      }
      ws.binaryType = "arraybuffer";
      this.ws = ws;
      const timeout = window.setTimeout(() => {
        if (!settled) {
          settled = true;
          reject({ code: "WS_TIMEOUT", message: "Voice connection timed out. Please try again." } as VoiceFailure);
        }
      }, 12000);
      ws.onopen = () => {
        ws.send(JSON.stringify({ type: "hello", context }));
      };
      ws.onmessage = (ev: MessageEvent) => {
        if (typeof ev.data === "string") {
          try {
            const msg = JSON.parse(ev.data) as VoiceEvent;
            if (msg.type === "ready" && !settled) {
              settled = true;
              window.clearTimeout(timeout);
              resolve();
            } else if (msg.type === "error" && !settled) {
              const e = msg as { code?: string; message?: string };
              if (e.code === "VOICE_UNAVAILABLE") {
                settled = true;
                window.clearTimeout(timeout);
                reject({ code: e.code, message: e.message || "Voice is unavailable." } as VoiceFailure);
                return;
              }
            }
            this.emit(msg);
          } catch {
            /* ignore malformed control frame */
          }
        } else if (ev.data instanceof ArrayBuffer) {
          this.schedulePcm(ev.data);
        }
      };
      ws.onerror = () => {
        if (!settled) {
          settled = true;
          window.clearTimeout(timeout);
          reject({ code: "WS_ERROR", message: "Could not connect to the voice service." } as VoiceFailure);
        }
      };
      ws.onclose = () => {
        if (!settled) {
          settled = true;
          window.clearTimeout(timeout);
          reject({ code: "WS_CLOSED", message: "Voice connection closed before it was ready." } as VoiceFailure);
        } else if (!this.stopped) {
          this.stopPlayback();
          this.emit({ type: "closed" });
        }
      };
    });
  }

  updateContext(context: Record<string, unknown>) {
    this.sendControl({ type: "context", context });
  }

  private sendControl(payload: Record<string, unknown>) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      try {
        this.ws.send(JSON.stringify(payload));
      } catch {
        /* socket closing */
      }
    }
  }

  private onMicFrame(pcm: ArrayBuffer, rms: number) {
    if (this.stopped) return;
    const ws = this.ws;
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(pcm);
      } catch {
        /* socket closing */
      }
    }
    // Local barge-in: user speaks over the bot -> stop playback at once and
    // tell the server to cancel TTS; echo cancellation keeps the bot's own
    // voice from crossing the threshold.
    if (this.playing) {
      if (rms > 0.055) {
        this.loudFrames += 1;
        const now = performance.now();
        if (this.loudFrames >= 2 && now - this.lastBargeAt > 700) {
          this.lastBargeAt = now;
          this.loudFrames = 0;
          this.interrupt();
          this.handlers.onLocalBarge?.();
        }
      } else {
        this.loudFrames = Math.max(0, this.loudFrames - 1);
      }
    } else {
      this.loudFrames = 0;
    }
  }

  interrupt() {
    this.stopPlayback();
    this.sendControl({ type: "interrupt" });
  }

  stopPlayback() {
    window.clearTimeout(this.drainTimer);
    for (const src of this.sources) {
      try {
        src.stop();
      } catch {
        /* already stopped */
      }
    }
    this.sources.clear();
    this.playHead = 0;
    this.playing = false;
    this.loudFrames = 0;
  }

  private schedulePcm(data: ArrayBuffer) {
    const ctx = this.playCtx;
    if (!ctx || ctx.state === "closed") return;
    const i16 = new Int16Array(data);
    if (!i16.length) return;
    if (ctx.state === "suspended") void ctx.resume().catch(() => {});
    const f32 = new Float32Array(i16.length);
    for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 32768;
    const buffer = ctx.createBuffer(1, f32.length, 16000);
    buffer.copyToChannel(f32, 0);
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    src.connect(ctx.destination);
    const startAt = Math.max(this.playHead, ctx.currentTime + 0.03);
    src.start(startAt);
    this.playHead = startAt + buffer.duration;
    this.playing = true;
    this.sources.add(src);
    src.onended = () => {
      this.sources.delete(src);
      if (!this.sources.size && this.playing) {
        this.playing = false;
        window.clearTimeout(this.drainTimer);
        this.drainTimer = window.setTimeout(() => {
          if (!this.sources.size) this.emit({ type: "bot_done" });
        }, 120);
      }
    };
  }

  // Two-note chime: rising when the user's speech is taken, falling-rising when the bot replies.
  playTing(kind: "user" | "bot") {
    const ctx = this.playCtx || this.micCtx;
    if (!ctx || ctx.state === "closed") return;
    void ctx.resume().catch(() => {});
    const now = ctx.currentTime;
    const notes: [number, number][] =
      kind === "user" ? [[1318.5, 0], [1760, 0.09]] : [[1568, 0], [1174.7, 0.08], [1568, 0.16]];
    for (const [freq, delay] of notes) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, now + delay);
      gain.gain.exponentialRampToValueAtTime(0.09, now + delay + 0.012);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + delay + 0.28);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + delay);
      osc.stop(now + delay + 0.3);
    }
  }

  private cleanupAudio() {
    try {
      this.worklet?.disconnect();
      this.source?.disconnect();
    } catch {
      /* ignore */
    }
    this.worklet = null;
    this.source = null;
    if (this.stream) {
      for (const track of this.stream.getTracks()) {
        try {
          track.stop();
        } catch {
          /* ignore */
        }
      }
    }
    this.stream = null;
    if (this.micCtx && this.micCtx.state !== "closed") void this.micCtx.close().catch(() => {});
    this.micCtx = null;
  }

  stop() {
    this.stopped = true;
    this.stopPlayback();
    if (this.ws) {
      const ws = this.ws;
      this.ws = null;
      try {
        ws.close(1000);
      } catch {
        /* ignore */
      }
    }
    this.cleanupAudio();
    if (this.playCtx && this.playCtx.state !== "closed") {
      const ctx = this.playCtx;
      window.setTimeout(() => void ctx.close().catch(() => {}), 400);
    }
    this.playCtx = null;
  }
}
