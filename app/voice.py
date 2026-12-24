"""Voice layer for the Fast Shop agent: Pipecat pipeline + Sarvam STT/TTS over WebSocket.

The browser streams 16 kHz mono PCM16 frames as binary WebSocket messages and
sends small JSON control messages (text, interrupt, context). The server streams
synthesized speech back as binary PCM16 and pushes JSON events so the chat rail
and the Mirror stay in sync with what was said. Business logic stays in
``app.agent.chat_turn``; this module only hears, speaks, and meters cost.
"""
from __future__ import annotations

import asyncio
from collections import deque
import json
import re
import time
import uuid

from fastapi import WebSocket
from loguru import logger

import app.agent as agent
import app.config as cfg
import app.skills as skills
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    ErrorFrame,
    Frame,
    InputAudioRawFrame,
    InputTransportMessageFrame,
    InterruptionFrame,
    OutputAudioRawFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.serializers.base_serializer import FrameSerializer
from pipecat.services.sarvam.stt import SarvamSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.workers.runner import WorkerRunner

class SpeechGatedAudioFilter(FrameProcessor):
    """Forward mic audio to STT only during speech (+ a short tail).

    Keeps a pre-roll buffer so the first word is never clipped, and passes all
    non-audio frames (including VAD start/stop, which drive STT flush and
    endpointing) straight through. VAD stays upstream and still hears every
    frame, so detection, barge-in and transcripts are unchanged; silence is
    simply not billed as streamed STT audio.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._speaking = False
        self._tail_until = 0.0
        self._pre_roll: deque[InputAudioRawFrame] = deque()
        self._pre_roll_bytes = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, VADUserStartedSpeakingFrame):
            self._speaking = True
            self._tail_until = 0.0
            while self._pre_roll:
                await self.push_frame(self._pre_roll.popleft(), direction)
            self._pre_roll_bytes = 0
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, VADUserStoppedSpeakingFrame):
            self._speaking = False
            self._tail_until = time.monotonic() + STT_TAIL_S
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, InputAudioRawFrame):
            now = time.monotonic()
            if self._speaking or now < self._tail_until:
                await self.push_frame(frame, direction)
                return
            self._pre_roll.append(frame)
            self._pre_roll_bytes += len(frame.audio)
            limit = int(STT_PRE_ROLL_S * BYTES_PER_SECOND)
            while self._pre_roll and self._pre_roll_bytes > limit:
                old = self._pre_roll.popleft()
                self._pre_roll_bytes -= len(old.audio)
            return
        await self.push_frame(frame, direction)


def _patch_sarvam_stt_proxy() -> None:
    """Sarvam's STT SDK uses the legacy websockets client, which ignores HTTPS_PROXY.

    Route it through the modern client with ``proxy=True`` (env proxy when set,
    direct otherwise) so streaming STT works both behind a proxy and on hosts
    with direct egress.
    """
    try:
        import websockets
        import sarvamai.speech_to_text_streaming.client as stt_sdk

        def _connect(uri, extra_headers=None, **kwargs):
            headers = extra_headers if extra_headers is not None else kwargs.pop("additional_headers", None)
            kwargs.pop("extra_headers", None)
            return websockets.connect(uri, additional_headers=headers, proxy=True, **kwargs)

        stt_sdk.websockets_client_connect = _connect
    except Exception:
        pass


_patch_sarvam_stt_proxy()

SAMPLE_RATE = 16000
BYTES_PER_SECOND = SAMPLE_RATE * 2
THINKING_FILLER_DELAY_S = 1.5
LLM_FILLER_SETTLE_S = 0.4
STT_PRE_ROLL_S = 0.3
STT_TAIL_S = 0.6
THINKING_LINE = "One moment, let me check that for you."
FALLBACK_LINE = "Sorry, I didn't catch that. Could you say it again?"
HOT_LINES = {THINKING_LINE, FALLBACK_LINE}
_CARD_FALLBACK = {
    "explore": "Here are a few frames I picked for you.",
    "dna": "Here are the closest matches to the frame you're wearing.",
    "confirm": "Your order is ready. Please confirm to place it.",
    "order": "Your order is placed.",
    "delivery": "Here is the delivery update for your PIN code.",
    "clarify": "I just need one more detail to continue.",
    "no_match": "I couldn't find a match for that. Try another style or budget.",
}
_MD_RE = re.compile(r"[*_`#>~|]+")
_RUPEE_RE = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)", re.I)
_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def stt_cost_paise(seconds: float) -> float:
    return max(0.0, float(seconds)) * cfg.SARVAM_STT_PAISE_PER_HOUR / 3600.0


def tts_cost_paise(chars: int) -> float:
    return max(0, int(chars)) * cfg.SARVAM_TTS_PAISE_PER_10K_CHARS / 10000.0


def speech_text_for(reply: dict) -> str:
    """The main line only (said before any options), cleaned for speech."""
    card = reply.get("card") if isinstance(reply, dict) else None
    raw = (reply or {}).get("message") or (card.get("question") if isinstance(card, dict) else "") or ""
    text = _EMOJI_RE.sub(" ", str(raw))
    text = _MD_RE.sub(" ", text)
    text = _RUPEE_RE.sub(lambda m: " " + m.group(1).replace(",", "") + " rupees", text)
    text = re.sub(r"\s+", " ", text).strip()
    # Drop list/option tails if the agent ever put them in the question line.
    text = re.split(r"\s(?:Options?|Choices?)\s*:", text, maxsplit=1, flags=re.I)[0].strip()
    if not text:
        reply_type = (reply or {}).get("type") or (card.get("type") if isinstance(card, dict) else "")
        text = _CARD_FALLBACK.get(reply_type, "Done.")
    limit = cfg.VOICE_MAX_SPEAK_CHARS
    if len(text) > limit:
        out, total = [], 0
        for sentence in _SENTENCE_RE.split(text):
            if total + len(sentence) + 1 > limit:
                break
            out.append(sentence)
            total += len(sentence) + 1
        if out:
            text = " ".join(out)
        else:
            cut = text[:limit]
            text = (cut.rsplit(" ", 1)[0] if " " in cut else cut).rstrip(",;:") + "."
    return text


class VoiceLink:
    """Serialized JSON control channel on the same WebSocket as the audio."""

    def __init__(self, websocket: WebSocket):
        self.websocket = websocket
        self._lock = asyncio.Lock()
        self.closed = False

    async def send(self, payload: dict) -> None:
        if self.closed:
            return
        try:
            async with self._lock:
                await self.websocket.send_text(json.dumps(payload, default=str))
        except Exception:
            self.closed = True


class VoiceSerializer(FrameSerializer):
    """Raw PCM16 mono 16 kHz audio both ways; JSON strings become control frames."""

    class InputParams(FrameSerializer.InputParams):
        audio_in_sample_rate: int = SAMPLE_RATE
        audio_out_sample_rate: int = SAMPLE_RATE
        ignore_rtvi_messages: bool = True

    def __init__(self, params: InputParams | None = None, **kwargs):
        super().__init__(params=params or self.InputParams(), **kwargs)

    async def serialize(self, frame: Frame) -> list[str | bytes]:
        if isinstance(frame, OutputAudioRawFrame) and frame.audio:
            if frame.sample_rate and frame.sample_rate != self.audio_out_sample_rate:
                return [await self._resample_audio_out(frame)]
            return [frame.audio]
        return []

    async def deserialize(self, data: str | bytes) -> list[Frame]:
        if isinstance(data, (bytes, bytearray)):
            if not data:
                return []
            return [InputAudioRawFrame(
                audio=bytes(data), sample_rate=self.audio_in_sample_rate or SAMPLE_RATE, num_channels=1)]
        if isinstance(data, str):
            try:
                msg = json.loads(data)
            except Exception:
                return []
            if isinstance(msg, dict):
                return [InputTransportMessageFrame(message=msg)]
        return []


_HOT_CACHE: dict[str, bytes] = {}


class VoiceState:
    """Per-connection state shared by the processors."""

    def __init__(self):
        self.bot_speaking = False
        self.pending_speech = False
        self.speak_started_at = 0.0
        self.last_spoken = ""
        self.last_spoken_at = 0.0
        self.turn_id = 0
        self.hot_cache = _HOT_CACHE
        self.capture_text: str | None = None
        self.capture_buf: bytearray | None = None


class VoiceOutputTap(FrameProcessor):
    """After TTS: reports first-audio latency, caches hot lines, surfaces errors."""

    def __init__(self, link: VoiceLink, state: VoiceState, **kwargs):
        super().__init__(**kwargs)
        self.channel = link
        self.state = state

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        st = self.state
        if isinstance(frame, TTSAudioRawFrame):
            if st.pending_speech:
                st.pending_speech = False
                st.bot_speaking = True
                first_ms = int((time.perf_counter() - st.speak_started_at) * 1000)
                await self.channel.send({
                    "type": "bot_start", "first_audio_ms": first_ms, "turn": st.turn_id})
            if st.capture_text is not None and st.capture_buf is not None:
                st.capture_buf.extend(frame.audio)
        elif isinstance(frame, TTSStoppedFrame):
            if st.capture_text is not None and st.capture_buf:
                st.hot_cache[st.capture_text] = bytes(st.capture_buf)
            st.capture_text = None
            st.capture_buf = None
            if st.bot_speaking:
                st.bot_speaking = False
                await self.channel.send({"type": "bot_done", "turn": st.turn_id})
        elif isinstance(frame, InterruptionFrame):
            st.pending_speech = False
            st.bot_speaking = False
            st.capture_text = None
            st.capture_buf = None
        elif isinstance(frame, ErrorFrame):
            logger.warning("voice pipeline error: {}", frame.error)
            await self.channel.send({
                "type": "voice_error", "message": str(frame.error)[:160],
                "fatal": bool(getattr(frame, "fatal", False))})
        await self.push_frame(frame, direction)


class VoiceAgentProcessor(FrameProcessor):
    """Listens for transcripts, runs the ordering agent, speaks the main line."""

    def __init__(self, link: VoiceLink, state: VoiceState, session_id: str,
                 context: dict | None = None, **kwargs):
        super().__init__(**kwargs)
        self.channel = link
        self.state = state
        self.session_id = session_id
        self.context: dict = dict(context or {})
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stt_seconds = 0.0
        self._turn_stt_seconds = 0.0
        self._turn_tts_chars = 0
        self._turn_count = 0
        self._gen = 0

    def _now_stt_seconds(self) -> float:
        secs = self._turn_stt_seconds + self._stt_seconds
        self._turn_stt_seconds = 0.0
        return secs

    def _is_echo(self, text: str) -> bool:
        st = self.state
        if not st.last_spoken or time.monotonic() - st.last_spoken_at > 8:
            return False
        heard = set(re.findall(r"[a-z0-9]+", text.lower()))
        spoken = set(re.findall(r"[a-z0-9]+", st.last_spoken.lower()))
        if not heard or not spoken:
            return False
        return len(heard & spoken) / len(heard) >= 0.6

    async def _barge_in(self) -> None:
        st = self.state
        was_speaking = st.bot_speaking or st.pending_speech
        self._gen += 1
        st.bot_speaking = False
        st.pending_speech = False
        st.capture_text = None
        st.capture_buf = None
        if was_speaking:
            await self.broadcast_interruption()
            await self.channel.send({"type": "bot_stop", "reason": "barge_in"})

    async def _say(self, text: str, turn: int) -> None:
        st = self.state
        if not text or self.state.turn_id != turn:
            return
        st.pending_speech = True
        st.speak_started_at = time.perf_counter()
        st.last_spoken = text
        st.last_spoken_at = time.monotonic()
        cached = st.hot_cache.get(text)
        if cached:
            st.capture_text = None
            st.capture_buf = None
            for i in range(0, len(cached), 3200):
                await self.push_frame(TTSAudioRawFrame(
                    audio=cached[i:i + 3200], sample_rate=SAMPLE_RATE, num_channels=1))

            async def finish_cached():
                await asyncio.sleep(len(cached) / BYTES_PER_SECOND + 0.05)
                if st.turn_id == turn and st.bot_speaking:
                    st.bot_speaking = False
                    await self.channel.send({"type": "bot_done", "turn": turn})
            self.create_task(finish_cached())
            return
        st.capture_text = text if text in HOT_LINES else None
        st.capture_buf = bytearray() if st.capture_text else None
        await self.push_frame(TTSSpeakFrame(text=text))

    async def _on_control(self, msg) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if kind == "text":
            text = str(msg.get("text") or "").strip()
            if text:
                self._turn_stt_seconds = 0.0
                self.create_task(self._handle_turn(text, "text"))
        elif kind == "interrupt":
            await self._barge_in()
        elif kind == "context":
            if isinstance(msg.get("context"), dict):
                self.context.update(msg["context"])
        elif kind == "hello":
            if isinstance(msg.get("context"), dict):
                self.context.update(msg["context"])

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        if isinstance(frame, InputAudioRawFrame):
            self._stt_seconds += len(frame.audio) / BYTES_PER_SECOND
        elif isinstance(frame, InputTransportMessageFrame):
            await self._on_control(frame.message)
        elif isinstance(frame, TranscriptionFrame):
            text = (frame.text or "").strip()
            if not text:
                pass
            elif not self._is_echo(text):
                self._turn_stt_seconds += self._stt_seconds
                self._stt_seconds = 0.0
                self.create_task(self._handle_turn(text, "voice"))
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            await self.channel.send({"type": "user_speech_start"})
            if self.state.bot_speaking or self.state.pending_speech or self.state.turn_id:
                await self._barge_in()
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            await self.channel.send({"type": "user_speech_stop"})
        await self.push_frame(frame, direction)

    async def _handle_turn(self, text: str, source: str) -> None:
        self._turn_count += 1
        turn = self._turn_count
        self.state.turn_id = turn
        gen = self._gen
        t0 = time.perf_counter()
        stt_secs = self._now_stt_seconds()
        self._turn_tts_chars = 0
        await self.channel.send({"type": "transcript", "text": text, "source": source, "turn": turn})

        reply_holder: dict = {}
        llm_started = asyncio.Event()

        async def filler():
            try:
                await asyncio.wait_for(llm_started.wait(), timeout=THINKING_FILLER_DELAY_S)
                await asyncio.sleep(LLM_FILLER_SETTLE_S)
            except asyncio.TimeoutError:
                pass
            if not reply_holder and self._gen == gen:
                await self.channel.send({"type": "thinking", "text": THINKING_LINE, "turn": turn})
                self._turn_tts_chars += len(THINKING_LINE)
                await self._say(THINKING_LINE, turn)

        filler_task = self.create_task(filler())

        def stage_sink(ev):
            if self._loop is None:
                return
            if ev.get("stage") == "intent_llm":
                self._loop.call_soon_threadsafe(llm_started.set)
            asyncio.run_coroutine_threadsafe(
                self.channel.send({"type": "stage", "label": ev.get("label", ""), "turn": turn}),
                self._loop)

        reply = None
        try:
            reply = await asyncio.to_thread(
                agent.chat_turn, text, self.session_id,
                stage_sink=stage_sink, context=dict(self.context) if self.context else None)
        except Exception:
            logger.exception("voice agent turn failed")
        reply_holder["done"] = True
        if not filler_task.done():
            filler_task.cancel()

        if not isinstance(reply, dict):
            await self.channel.send({"type": "error", "message": "Something went wrong. Please try again."})
            if self._gen == gen and self.state.turn_id == turn:
                self._turn_tts_chars += len(FALLBACK_LINE)
                await self._say(FALLBACK_LINE, turn)
            reply = {}

        new_sid = _valid_uuid(reply.get("session_id")) if isinstance(reply, dict) else None
        if new_sid and new_sid != self.session_id:
            self.session_id = new_sid
            await self.channel.send({"type": "session", "session_id": new_sid})
        speech = speech_text_for(reply) if reply else FALLBACK_LINE
        await self.channel.send({
            "type": "card", "payload": reply, "speak": speech, "turn": turn,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        })
        if reply and self._gen == gen and self.state.turn_id == turn:
            self._turn_tts_chars += len(speech)
            await self._say(speech, turn)

        stt_paise = stt_cost_paise(stt_secs)
        tts_paise = tts_cost_paise(self._turn_tts_chars)
        voice_paise = stt_paise + tts_paise
        llm = (reply or {}).get("llm") or {}
        usage = await asyncio.to_thread(agent.add_voice_usage, self.session_id, voice_paise, 1)
        if not usage:
            usage = (reply or {}).get("usage") or {}
        await self.channel.send({
            "type": "usage", "turn": turn,
            "turn_llm_calls": int(llm.get("calls") or 0),
            "turn_llm_cost_paise": int(llm.get("cost_paise") or 0),
            "turn_stt_paise": round(stt_paise, 2),
            "turn_tts_paise": round(tts_paise, 2),
            "turn_voice_paise": round(voice_paise, 2),
            "turn_stt_seconds": round(stt_secs, 2),
            "turn_tts_chars": int(self._turn_tts_chars),
            "session": usage,
        })
        self.create_task(self._log_voice_trace(turn, text, speech, stt_secs,
                                               self._turn_tts_chars, voice_paise,
                                               reply, int((time.perf_counter() - t0) * 1000)))

    async def _log_voice_trace(self, turn, text, speech, stt_secs, tts_chars, voice_paise,
                               reply, latency_ms):
        row = (
            self.session_id, f"voice_{turn}", "voice_sarvam",
            json.dumps({"text": text[:400], "stt_seconds": round(stt_secs, 2)}, default=str),
            json.dumps({
                "speech": speech[:400], "tts_chars": int(tts_chars),
                "first_audio_ms": (reply or {}).get("llm", {}).get("first_audio_ms"),
                "latency_ms": latency_ms,
            }, default=str),
            int(latency_ms), 0, int(round(voice_paise)), None, 0, False,
        )
        try:
            await asyncio.to_thread(self._write_row, row)
        except Exception:
            pass

    @staticmethod
    def _write_row(row):
        if not row[0]:
            return
        import app.db as db
        db.execute(skills.TRACE_INSERT, list(row))


def _valid_uuid(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return str(uuid.UUID(str(value)))
    except Exception:
        return None


async def handle_websocket(websocket: WebSocket, session_id: str | None = None) -> None:
    """Entry point for ``/ws/voice``: one Pipecat pipeline per connection."""
    await websocket.accept()
    link = VoiceLink(websocket)
    if not cfg.SARVAM_API_KEY:
        await link.send({
            "type": "error", "code": "VOICE_UNAVAILABLE",
            "message": "Voice is not configured on the server yet."})
        await websocket.close(code=1011)
        return
    sid = _valid_uuid(session_id) or str(uuid.uuid4())
    state = VoiceState()
    transport = FastAPIWebsocketTransport(websocket, params=FastAPIWebsocketParams(
        audio_in_enabled=True,
        audio_in_sample_rate=SAMPLE_RATE,
        audio_in_channels=1,
        audio_out_enabled=True,
        audio_out_sample_rate=SAMPLE_RATE,
        audio_out_channels=1,
        add_wav_header=False,
        allowed_origins=[],
        serializer=VoiceSerializer(),
    ))
    vad = SileroVADAnalyzer(
        sample_rate=SAMPLE_RATE,
        params=VADParams(confidence=0.55, start_secs=0.15, stop_secs=0.30, min_volume=0.35),
    )
    stt = SarvamSTTService(
        api_key=cfg.SARVAM_API_KEY,
        sample_rate=SAMPLE_RATE,
        settings=SarvamSTTService.Settings(model=cfg.VOICE_STT_MODEL),
    )
    tts = SarvamTTSService(
        api_key=cfg.SARVAM_API_KEY,
        sample_rate=SAMPLE_RATE,
        settings=SarvamTTSService.Settings(
            model=cfg.VOICE_TTS_MODEL, voice=cfg.VOICE_TTS_VOICE,
            language=cfg.VOICE_TTS_LANGUAGE, min_buffer_size=30),
    )
    agent_proc = VoiceAgentProcessor(link=link, state=state, session_id=sid)
    tap = VoiceOutputTap(link=link, state=state)
    pipeline = Pipeline([
        transport.input(),
        VADProcessor(vad_analyzer=vad),
        SpeechGatedAudioFilter(),
        stt,
        agent_proc,
        tts,
        tap,
        transport.output(),
    ])
    worker = PipelineWorker(pipeline, idle_timeout_secs=None, cancel_on_idle_timeout=False)
    runner = WorkerRunner()
    await runner.add_workers(worker)

    @transport.event_handler("on_client_connected")
    async def _on_connected(_transport, _ws):
        await link.send({
            "type": "ready", "session_id": sid, "sample_rate": SAMPLE_RATE,
            "format": "pcm_s16le", "voice": cfg.VOICE_TTS_VOICE})

    @transport.event_handler("on_client_disconnected")
    async def _on_disconnected(_transport, _ws):
        link.closed = True
        try:
            await runner.cancel()
        except Exception:
            pass

    try:
        await runner.run(worker)
    except Exception:
        logger.exception("voice session ended with error")
    finally:
        link.closed = True
