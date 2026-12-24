"""Performance budgets: DB round trips, prompt size, STT gating, stock cache."""
import asyncio
from contextlib import contextmanager

import psycopg

import app.agent as agent
import app.db as db
import app.llm as llm
import app.skills as skills
import app.voice as voice
from pipecat.frames.frames import (
    InputAudioRawFrame, VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
from pipecat.processors.frame_processor import FrameDirection


def test_llm_prompt_budget():
    prompt = llm.turn_system_prompt()
    # Measured production ratio is ~3.5 chars/token; 4700 chars ~= 1350 tokens,
    # down from 7600 chars / ~2180 tokens before compaction.
    assert len(prompt) <= 4700
    for token in ("VALID_SHAPES", "VALID_COLORS", "VALID_RIM_TYPES",
                  "harry_potter_round_wire", "wedding_festive",
                  "not_bright_pink", "Rimless", "Ultem"):
        assert token in prompt


def test_db_pool_has_no_per_checkout_health_query():
    assert db.pool()._check is None


def test_db_helper_retries_once_on_dead_connection(monkeypatch):
    attempts = {"n": 0}

    class FakeConn:
        def execute(self, sql, params=None):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise psycopg.OperationalError("server closed the connection")
            return self

        def fetchone(self):
            return ({"ok": 1},)

    @contextmanager
    def conn():
        yield FakeConn()

    class FakePool:
        def connection(self):
            return conn()

    monkeypatch.setattr(db, "pool", lambda: FakePool())
    assert db.call("some_fn", []) == {"ok": 1}
    assert attempts["n"] == 2


def test_stock_snapshot_is_cached_and_invalidated(monkeypatch):
    calls = {"n": 0}
    row = [{"sku_id": "SYN-A", "atp": 5}]

    def fake_query(sql, params=None):
        calls["n"] += 1
        return row

    monkeypatch.setattr(skills.db, "query", fake_query)
    skills.invalidate_stock()
    first = skills.stock_snapshot()
    for _ in range(4):
        assert skills.stock_snapshot() == first
    assert calls["n"] == 1
    skills.invalidate_stock()
    skills.stock_snapshot()
    assert calls["n"] == 2


def test_deterministic_turn_stays_within_round_trip_budget(monkeypatch):
    agent.chat_turn("show me round frames", None)
    calls = {"n": 0}
    orig = db._run

    def counted(fn):
        calls["n"] += 1
        return orig(fn)

    monkeypatch.setattr(db, "_run", counted)
    r = agent.chat_turn("what about rectangle ones", None)
    assert (r.get("llm") or {}).get("calls", 0) == 0
    assert calls["n"] <= 3


def test_rotation_and_deadline_phrases_skip_llm():
    import app.intent as intent
    for msg in ("something different", "another one",
                "I need my order delivered in 2 days"):
        slots = intent.parse(msg)
        assert not intent.needs_llm(slots), msg
        assert skills.is_llm_fast_path(msg, slots), msg


def test_speech_gated_filter_forwards_only_speech_audio():
    class Recorder(voice.SpeechGatedAudioFilter):
        def __init__(self):
            super().__init__()
            self.out = []

        async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
            self.out.append(frame)

    async def run():
        f = Recorder()
        aud = lambda: InputAudioRawFrame(audio=b"x" * 320, sample_rate=16000,
                                         num_channels=1)
        for _ in range(10):
            await f.process_frame(aud(), FrameDirection.DOWNSTREAM)
        assert not f.out
        await f.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        for _ in range(5):
            await f.process_frame(aud(), FrameDirection.DOWNSTREAM)
        await f.process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        for _ in range(3):
            await f.process_frame(aud(), FrameDirection.DOWNSTREAM)
        f._tail_until = 0
        for _ in range(4):
            await f.process_frame(aud(), FrameDirection.DOWNSTREAM)
        audio_out = [x for x in f.out if isinstance(x, InputAudioRawFrame)]
        # 10 pre-roll frames + 5 speech + 3 tail; later silence is buffered only.
        assert len(audio_out) == 18
        kinds = {type(x) for x in f.out if not isinstance(x, InputAudioRawFrame)}
        assert kinds == {VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame}

    asyncio.run(run())
