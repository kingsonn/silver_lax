"""SureCart API — multi-turn agent, legacy single-shot skills, traces, UI."""
import gzip
import json
import os
import queue
import re
import threading
import time
from collections import deque
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import (FileResponse, JSONResponse, Response,
                               StreamingResponse)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.datastructures import MutableHeaders
from starlette.middleware.gzip import GZipMiddleware

import app.agent as agent
import app.config as cfg
import app.db as db
import app.guard as guard
import app.llm as llm
import app.skills as skills

app = FastAPI(title="Lenskart Fast Shop", version="0.2.0")

# Heavy nested records the mirror never reads; stripped when the UI asks for ?lite=1.
_FRAMES_LITE_DROP = ("details", "geometry", "inferredFields", "record")


def _accepts_brotli(scope) -> bool:
    for key, value in scope.get("headers", []):
        if key.lower() != b"accept-encoding":
            continue
        for part in value.decode("latin-1").lower().split(","):
            token, _, params = part.partition(";")
            if token.strip() != "br":
                continue
            q = params.strip()
            if q.startswith("q="):
                try:
                    return float(q[2:]) > 0
                except ValueError:
                    return True
            return True
    return False


class EdgeDeliveryMiddleware:
    """Long-lived cache headers for static files and Brotli/gzip for pre-compressed tracker files."""

    _WEEK = "public, max-age=604800"
    _YEAR = "public, max-age=31536000, immutable"

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        serve_br = False
        if path.startswith("/mediapipe/") and _accepts_brotli(scope):
            name = path[len("/mediapipe/"):]
            if name.endswith(".gz"):
                name = name[:-3]
            if (MEDIA_DIR / f"{name}.br").is_file():
                serve_br = True
                br_path = f"/mediapipe/{name}.br"
                scope = {**scope, "path": br_path, "raw_path": br_path.encode("latin-1")}
        media_cache = self._WEEK

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if path.startswith("/mediapipe/") and path.endswith(".gz"):
                    headers["Content-Encoding"] = "br" if serve_br else "gzip"
                    headers["Content-Type"] = (
                        "application/wasm" if path.endswith(".wasm.gz") else "application/octet-stream"
                    )
                    headers["Vary"] = "Accept-Encoding"
                    headers["Cache-Control"] = media_cache
                elif path.startswith("/mediapipe/") and serve_br:
                    headers["Content-Encoding"] = "br"
                    headers["Content-Type"] = (
                        "application/javascript" if path.endswith(".js") else "application/octet-stream"
                    )
                    headers["Vary"] = "Accept-Encoding"
                    headers["Cache-Control"] = media_cache
                elif path.startswith(("/mediapipe/", "/frames/")) or path == "/sample-face.jpg":
                    headers["Cache-Control"] = self._WEEK
                elif path.startswith("/assets/"):
                    headers["Cache-Control"] = self._YEAR
                elif path.startswith("/api/frames"):
                    headers["Cache-Control"] = "public, max-age=300"
                elif path in ("/", "/index.html"):
                    headers["Cache-Control"] = "no-cache"
            await send(message)

        await self.app(scope, receive, send_with_headers)


app.add_middleware(EdgeDeliveryMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=512, compresslevel=6)
_rate: dict[str, deque] = {}
APP_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = APP_ROOT / "frontend"
DIST_DIR = FRONTEND_DIR / "dist"
PUBLIC_DIR = FRONTEND_DIR / "public"
FRAMES_DIR = (DIST_DIR / "frames") if (DIST_DIR / "frames").is_dir() else (PUBLIC_DIR / "frames")
MEDIA_DIR = (DIST_DIR / "mediapipe") if (DIST_DIR / "mediapipe").is_dir() else (PUBLIC_DIR / "mediapipe")
_FRAMES: list[dict] | None = None
_FRAMES_LOADED_AT = 0.0
_FRAMES_TTL = 300.0
_FRAMES_LOCK = threading.Lock()
_FRAMES_FAIL_AT = 0.0
_FRAMES_FAIL_COOLDOWN = 15.0
_FRAMES_SNAPSHOT = APP_ROOT / ".cache" / "frames-snapshot.json.gz"


def _snapshot_write(records: list[dict]) -> None:
    try:
        _FRAMES_SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        tmp = _FRAMES_SNAPSHOT.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump(records, fh)
        tmp.replace(_FRAMES_SNAPSHOT)
    except OSError:
        pass


def _snapshot_read() -> list[dict] | None:
    try:
        with gzip.open(_FRAMES_SNAPSHOT, "rt", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) and data else None
    except (OSError, ValueError):
        return None


def _frames() -> list[dict]:
    global _FRAMES, _FRAMES_LOADED_AT, _FRAMES_FAIL_AT
    now = time.monotonic()
    if _FRAMES is not None and (
        now - _FRAMES_LOADED_AT < _FRAMES_TTL
        or now - _FRAMES_FAIL_AT < _FRAMES_FAIL_COOLDOWN
    ):
        return _FRAMES
    with _FRAMES_LOCK:
        now = time.monotonic()
        if _FRAMES is not None and (
            now - _FRAMES_LOADED_AT < _FRAMES_TTL
            or now - _FRAMES_FAIL_AT < _FRAMES_FAIL_COOLDOWN
        ):
            return _FRAMES
        try:
            with db.pool().connection(timeout=5) as conn:
                rows = conn.execute(
                    "select record from frame_profiles order by sku_id"
                ).fetchall()
            records = [row[0] for row in rows]
            if not records:
                raise RuntimeError("frame_profiles is empty")
            _FRAMES = records
            _FRAMES_LOADED_AT = now
            _snapshot_write(records)
        except Exception:
            _FRAMES_FAIL_AT = time.monotonic()
            if _FRAMES is None:
                _FRAMES = _snapshot_read()
                if _FRAMES is not None:
                    _FRAMES_LOADED_AT = time.monotonic()
            if _FRAMES is None:
                raise
    return _FRAMES


class ShopIn(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    pincode: str | None = Field(default=None, pattern=r"^\d{6}$")
    max_eta_days: int = Field(default=7, ge=1, le=15)
    rx: dict | None = None
    gold_approved: bool = False
    session_id: str | None = None


class CommitIn(BaseModel):
    session_id: str
    items: list[dict]
    pincode: str = Field(pattern=r"^\d{6}$")
    expected_total_paise: int = Field(ge=0)
    max_eta_days: int = Field(default=7, ge=1, le=15)
    idempotency_key: str = Field(min_length=8, max_length=120)


class ChatContext(BaseModel):
    selected_sku: str | None = Field(default=None, max_length=80)
    appearance: dict | None = None
    mirror_rx: dict | None = None
    pincode: str | None = Field(default=None, pattern=r"^\d{6}$")


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    session_id: str | None = None
    customer_id: str | None = Field(default=None, max_length=40)
    allow_llm: bool = True
    force_llm_fail: int | None = None
    idempotency_key: str | None = Field(default=None, max_length=120)
    today: str | None = None
    context: ChatContext | None = None


@app.exception_handler(Exception)
async def unhandled(request, exc):
    # never leak a raw 4xx/5xx stack to the user
    return JSONResponse(status_code=502, content={
        "error": {"code": "UPSTREAM", "message": "Something went wrong. Please retry."}})


@app.get("/healthz")
def healthz():
    try:
        db.one("select 1 as ok")
        return {"status": "ok"}
    except Exception:
        return JSONResponse(status_code=503, content={"status": "down"})


_IMG_HOSTS = {"static5.lenskart.com", "assets.lenskart.com",
              "static.lenskart.com", "lookr-static.lenskart.com"}
_IMG_CACHE: dict[str, tuple[bytes, str]] = {}


@app.get("/img")
def img_proxy(u: str):
    from urllib.parse import unquote, urlparse
    import urllib.request
    url = unquote(u)
    p = urlparse(url)
    if p.scheme != "https" or (p.hostname or "") not in _IMG_HOSTS:
        raise HTTPException(status_code=400, detail="Unsupported image host")
    hit = _IMG_CACHE.get(url)
    if hit:
        return Response(content=hit[0], media_type=hit[1],
                        headers={"Cache-Control": "public, max-age=86400"})
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://www.lenskart.com/",
            "Accept": "image/*",
        })
        with urllib.request.urlopen(req, timeout=4) as r:
            data = r.read(2_000_000)
            ctype = r.headers.get_content_type() or "image/jpeg"
        if len(_IMG_CACHE) < 300:
            _IMG_CACHE[url] = (data, ctype)
        return Response(content=data, media_type=ctype,
                        headers={"Cache-Control": "public, max-age=86400"})
    except Exception:
        raise HTTPException(status_code=404, detail="Image unavailable")


@app.get("/api/featured")
def featured():
    try:
        rows = db.query(
            "select sku_id, title, brand, frame_color, frame_shape, frame_type, "
            "frame_size, price_paise, classification from catalog "
            "where classification in ('eyeframe', 'sunglasses') "
            "order by case when classification = 'eyeframe' then 0 else 1 end, "
            "price_paise asc limit 8")
    except Exception:
        rows = []
    products = []
    for r in rows:
        paise = int(r.get("price_paise") or 0)
        products.append({
            "sku_id": r["sku_id"],
            "title": r.get("title") or "Frame",
            "brand": r.get("brand") or "",
            "color": r.get("frame_color") or "Black",
            "shape": r.get("frame_shape") or "Rectangle",
            "type": r.get("frame_type") or "Full Rim",
            "size": r.get("frame_size") or "",
            "classification": r.get("classification") or "eyeframe",
            "price_paise": paise,
            "price_label": f"\u20b9{paise // 100:,}",
        })
    return {"products": products}


def _client_ip(request: Request) -> str:
    xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if xff:
        return xff
    return request.client.host if request.client else "anon"


def _rate_ok(key: str) -> tuple[bool, int]:
    now = time.time()
    dq = _rate.setdefault(key, deque())
    while dq and dq[0] < now - 60:
        dq.popleft()
    if len(dq) >= cfg.RATE_LIMIT_PER_MIN:
        retry = max(1, int(60 - (now - dq[0])) + 1)
        return False, retry
    dq.append(now)
    return True, 0


def _eval_bypass(request: Request) -> bool:
    return bool(request.headers.get(cfg.EVAL_BYPASS_HEADER))


def rate_ok(user: str) -> bool:
    ok, _ = _rate_ok(user)
    return ok


def _forced_llm_failure(request: Request, body_value):
    if body_value is not None:
        return int(body_value)
    raw = request.headers.get(cfg.LLM_FORCE_FAIL_HEADER)
    if raw:
        try:
            return int(raw)
        except ValueError:
            return 504
    return None


def _today(value):
    if value:
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def _rate_limited_response(request: Request, message: str):
    trace_sid = None
    try:
        sid = request.headers.get("x-session-id")
        if sid:
            trace_sid = sid
    except Exception:
        pass
    try:
        req_meta = {"path": request.url.path}
        if os.environ.get("EVAL_SCOPE") == "1":
            req_meta["eval"] = True
        db.execute(
            "insert into trace_logs (session_id, step, tool, request, response, ms, "
            "tokens, cost_paise, guard_verdict, llm_calls, rate_limited) "
            "values (%s, %s, %s, %s, %s, 0, 0, 0, %s, 0, true)",
            [trace_sid, "0", "rate_limit", json.dumps(req_meta),
             json.dumps({"rate_limited": True}), "RATE_LIMITED"])
    except Exception:
        pass
    return JSONResponse(status_code=429, headers={"Retry-After": "60"}, content={
        "error": {
            "code": "RATE_LIMITED",
            "message": ("You've sent 10 messages in the last minute. Wait about a "
                        "minute and try again — nothing was charged and no order "
                        "was placed."),
        },
        "rate_limited": True,
        "trace": {"rate_limited": True, "llm_calls": 0},
    })


@app.post("/shop")
def shop(body: ShopIn, request: Request):
    if not _eval_bypass(request) and not rate_ok(f"shop:{_client_ip(request)}"):
        raise HTTPException(status_code=429, detail="Too many requests, slow down.")
    t0 = time.time()
    result = skills.run_session(body.query, pincode=body.pincode)
    result["latency_ms"] = int((time.time() - t0) * 1000)
    llm_calls = sum(1 for s in result.get("trace", []) if s.get("tool") == "intent_llm")
    result["llm_calls"] = llm_calls
    return result


@app.post("/cart/commit")
def commit(body: CommitIn):
    trace = skills.Trace(body.session_id)
    result = skills.commit_cart(
        idempotency_key=body.idempotency_key, session_id=body.session_id,
        items=body.items, pincode=body.pincode,
        expected_total_paise=body.expected_total_paise,
        max_eta_days=body.max_eta_days, customer_id=None,
        has_active_gold=False, use_gold=False, payment_status="UNPAID",
        max_budget_paise=None, trace=trace)
    trace.flush()
    return result


@app.post("/chat")
def chat(body: ChatIn, request: Request):
    if not _eval_bypass(request) and cfg.RATE_LIMIT_ENABLED:
        ok, _ = _rate_ok(f"chat:{_client_ip(request)}")
        if not ok:
            return _rate_limited_response(request, body.message)
    force = _forced_llm_failure(request, body.force_llm_fail)
    context = body.context.model_dump(exclude_none=True) if body.context else None
    return agent.chat_turn(
        body.message, session_id=body.session_id, customer_id=body.customer_id,
        allow_llm=body.allow_llm, force_llm_fail=force,
        idempotency_key=body.idempotency_key, today=_today(body.today),
        context=context)


@app.patch("/api/sessions/{session_id}/context")
def patch_session_context(session_id: str, body: ChatContext):
    updated = agent.update_session_context(
        session_id, body.model_dump(exclude_none=True))
    if updated is None:
        raise HTTPException(status_code=404, detail="session not found")
    return updated


@app.get("/api/sessions/{session_id}/usage")
def get_session_usage(session_id: str):
    usage = agent.session_usage(session_id)
    if usage is None:
        return {"session_id": session_id, "llm_calls": 0, "llm_cost_paise": 0,
                "voice_cost_paise": 0, "voice_requests": 0, "total_cost_paise": 0}
    return usage


@app.websocket("/ws/voice")
async def voice_ws(websocket: WebSocket, session_id: str | None = None):
    import app.voice as voice
    await voice.handle_websocket(websocket, session_id=session_id)


def _reply_lead_text(res: dict) -> str:
    card = res.get("card") if isinstance(res, dict) else None
    if isinstance(card, dict):
        lead = card.get("question") or card.get("summary")
        if isinstance(lead, str) and lead:
            return lead
    msg = res.get("message") if isinstance(res, dict) else ""
    return msg if isinstance(msg, str) else ""


def _stream_chunks(text: str):
    parts = re.findall(r"\S+\s*", text or "")
    for i in range(0, len(parts), 3):
        chunk = "".join(parts[i:i + 3])
        if chunk:
            yield chunk


@app.post("/chat/stream")
def chat_stream(body: ChatIn, request: Request):
    if not _eval_bypass(request) and cfg.RATE_LIMIT_ENABLED:
        ok, _ = _rate_ok(f"chat:{_client_ip(request)}")
        if not ok:
            return _rate_limited_response(request, body.message)
    force = _forced_llm_failure(request, body.force_llm_fail)
    today = _today(body.today)
    q: queue.Queue = queue.Queue()
    sentinel = object()
    holder: dict = {}

    def sink(ev):
        q.put(("stage", ev))

    context = body.context.model_dump(exclude_none=True) if body.context else None

    def work():
        try:
            holder["res"] = agent.chat_turn(
                body.message, session_id=body.session_id,
                customer_id=body.customer_id, allow_llm=body.allow_llm,
                force_llm_fail=force, idempotency_key=body.idempotency_key,
                today=today, stage_sink=sink, context=context)
        except Exception:
            holder["err"] = ("I hit an unexpected error while working on that. "
                             "Nothing was charged — please send your message again.")
        finally:
            q.put(sentinel)

    threading.Thread(target=work, daemon=True).start()

    def gen():
        while True:
            item = q.get()
            if item is sentinel:
                break
            _, ev = item
            yield "data: " + json.dumps({
                "type": "stage", "stage": ev.get("stage"),
                "label": ev.get("label"),
                "t": int(time.time() * 1000)}) + "\n\n"
        if "res" in holder:
            res = holder["res"]
            for chunk in _stream_chunks(_reply_lead_text(res)):
                yield "data: " + json.dumps({"type": "text", "delta": chunk}) + "\n\n"
            card_event = {"type": "card", "payload": res,
                          "active_constraints": res.get("active_constraints", []),
                          "suggested_sku_id": res.get("suggested_sku_id")}
            yield "data: " + json.dumps(card_event, default=str) + "\n\n"
            yield "data: " + json.dumps({
                "type": "done", "latency_ms": res.get("latency_ms"),
                "session_id": res.get("session_id")}) + "\n\n"
        else:
            yield "data: " + json.dumps({
                "type": "error",
                "message": holder.get("err", "Something went wrong. Please retry."),
            }) + "\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/trace/{session_id}")
def traces(session_id: str):
    rows = db.query(
        "select id, step, tool, request, response, ms, tokens, cost_paise, "
        "guard_verdict, llm_calls, rate_limited, created_at "
        "from trace_logs where session_id::text = %s order by id",
        [session_id])
    cost = sum(r["cost_paise"] or 0 for r in rows)
    return {"session_id": session_id, "steps": rows, "cost_paise": cost,
            "llm_calls": sum(r["llm_calls"] or 0 for r in rows),
            "tools": [r["tool"] for r in rows if r["tool"]]}


@app.post("/eval/reset")
def eval_reset(request: Request, reseed: int = 1):
    if not _eval_bypass(request):
        raise HTTPException(status_code=403, detail="eval header required")
    from db import seed
    with db.pool().connection() as conn:
        seed.reset_eval_state(conn, reseed=bool(reseed))
    llm.reset_breaker()
    return {"status": "reset"}


@app.get("/eval/breaker")
def eval_breaker():
    return llm.breaker_state()


@app.post("/eval/breaker/reset")
def eval_breaker_reset(request: Request):
    if not _eval_bypass(request):
        raise HTTPException(status_code=403, detail="eval header required")
    llm.reset_breaker()
    return llm.breaker_state()


@app.get("/api/frames")
def list_frames(lite: int = 0):
    frames = _frames()
    if lite:
        frames = [{k: v for k, v in f.items() if k not in _FRAMES_LITE_DROP} for f in frames]
    return {"count": len(frames), "frames": frames}


@app.get("/api/frames/{frame_id}")
def get_frame(frame_id: str):
    for frame in _frames():
        if frame.get("id") == frame_id:
            return frame
    raise HTTPException(status_code=404, detail="frame not found")


for _prefix, _directory in (("/frames", FRAMES_DIR), ("/mediapipe", MEDIA_DIR)):
    if _directory.is_dir():
        app.mount(_prefix, StaticFiles(directory=str(_directory)), name=_prefix.strip("/"))

if DIST_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=str(DIST_DIR / "assets")), name="assets")


@app.get("/")
def index():
    file = DIST_DIR / "index.html"
    if file.exists():
        return FileResponse(str(file))
    return {"status": "ok", "service": "surecart", "ui": "build frontend with npm run build"}


_API_PREFIXES = ("api/", "chat/", "shop/", "cart/", "trace/", "eval/", "healthz")


@app.get("/{path:path}")
def spa_or_asset(path: str):
    if path in ("api", "chat", "shop", "cart", "trace", "eval") or path.startswith(_API_PREFIXES):
        raise HTTPException(status_code=404, detail="not found")
    if DIST_DIR.is_dir():
        candidate = (DIST_DIR / path).resolve()
        if candidate.is_file() and DIST_DIR.resolve() in candidate.parents:
            return FileResponse(str(candidate))
        index_file = DIST_DIR / "index.html"
        if index_file.exists():
            return FileResponse(str(index_file))
    raise HTTPException(status_code=404, detail="ui not built")
