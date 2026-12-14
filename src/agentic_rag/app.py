"""API HTTP (FastAPI). Chạy: python -m agentic_rag.cli serve   hoặc   uvicorn agentic_rag.app:app"""

from __future__ import annotations

import math
import os
import pathlib
import time
from dataclasses import replace
from datetime import date

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent.evidence import EvidenceStore
from .agent.memory import SessionStore, make_session_store
from .config import Settings
from .confirmations import PendingActions, make_confirm_callback
from .factory import build_app
from .llm.base import ToolCall
from .ratelimit import RateLimiter, client_key
from .tools.base import ToolContext

# -------------------------------------------------
# Configuration & FastAPI app
# -------------------------------------------------
# Tool ghi qua API mặc định TẮT. Bật bằng API_WRITE_TOOLS=1: tool ghi không chạy ngay mà tạo yêu cầu chờ xác nhận (POST /confirm).
WRITE_TOOLS = os.getenv("API_WRITE_TOOLS", "0") == "1"
settings = replace(Settings.from_env(), enable_write_tools=WRITE_TOOLS)
app = FastAPI(title="Agentic RAG", version="0.1.0")
_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]  # production: CORS_ORIGINS=https://ten-mien.com
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_methods=["*"],        # GET, POST, OPTIONS, v.v.
    allow_headers=["*"],        # Accept, Content-Type, X-User-Id, X-Api-Key …
)

# Serve simple UI for SSE demo (frontend/index.html)
frontend_path = pathlib.Path(__file__).parents[2] / "frontend"

_engine = None
_sessions = make_session_store(settings)
_rate_limiter = RateLimiter.from_env()   # None nếu API_RATE_LIMIT_PER_MIN=0
_pending = PendingActions(ttl_s=float(os.getenv("CONFIRM_TTL_S", "600")))


def engine():
    global _engine
    if _engine is None:
        _engine = build_app(settings)
    return _engine


def rate_limit(request: Request) -> None:
    if _rate_limiter is None:
        return
    ok, wait = _rate_limiter.check(client_key(request))
    if not ok:
        raise HTTPException(429, "Bạn gửi quá nhanh, vui lòng thử lại sau ít giây.", headers={"Retry-After": str(max(1, math.ceil(wait)))})


# -------------------------------------------------
# Request models
# -------------------------------------------------
class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=64)


class ConfirmRequest(BaseModel):
    action_id: str = Field(min_length=1, max_length=64)
    approve: bool = True


# -------------------------------------------------
# Error handling
# -------------------------------------------------
@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": f"HTTP_{exc.status_code}", "message": str(exc.detail)}},
        headers=exc.headers,   # giữ Retry-After của lỗi 429
    )


def _check_key(x_api_key: str | None) -> None:
    expected = os.getenv("API_KEY")
    if expected and x_api_key != expected:
        raise HTTPException(401, "API key không hợp lệ")


def _confirm_cb(user_id: str | None, session_id: str):
    return make_confirm_callback(_pending, user_id, session_id) if WRITE_TOOLS else None


# -------------------------------------------------
# Health endpoint
# -------------------------------------------------
@app.get("/health")
def health():
    e = engine()
    return {
        "status": "ok",
        "chunks": e.pipeline.store.count(),
        "llm": settings.llm_provider,
        "session_store": settings.session_store,
    }


# -------------------------------------------------
# Synchronous chat endpoint
# -------------------------------------------------
@app.post("/chat", dependencies=[Depends(rate_limit)])
def chat(
    req: ChatRequest,
    x_user_id: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
):
    _check_key(x_api_key)
    session = _sessions.get(req.session_id, x_user_id)
    if session.user_id != x_user_id:
        raise HTTPException(403, "Session không thuộc về người dùng này")
    ans = engine().ask(req.message, session, user_id=x_user_id, confirm=_confirm_cb(x_user_id, session.id))
    out = {**ans.to_dict(), "session_id": session.id}
    if WRITE_TOOLS and x_user_id:
        out["pending_actions"] = [a.public() for a in _pending.list_for(x_user_id, session.id)]
    return out


# -------------------------------------------------
# Streaming chat endpoint (SSE) – includes TTFT measurement
# -------------------------------------------------
@app.post("/chat/stream", dependencies=[Depends(rate_limit)])
def chat_stream(
    req: ChatRequest,
    x_user_id: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
):
    _check_key(x_api_key)
    session = _sessions.get(req.session_id, x_user_id)
    if session.user_id != x_user_id:
        raise HTTPException(403, "Session không thuộc về người dùng này")

    request_start = time.time()

    def event_generator():
        first = True
        for event in engine().ask_stream(req.message, session, user_id=x_user_id, confirm=_confirm_cb(x_user_id, session.id)):
            if first:
                ttft_ms = int((time.time() - request_start) * 1000)
                # Thêm TTFT vào metadata của event đầu tiên
                if hasattr(event, "metadata") and isinstance(event.metadata, dict):
                    event.metadata["ttft_ms"] = ttft_ms
                first = False
            if event.event == "done" and WRITE_TOOLS and x_user_id:   # kèm các yêu cầu chờ xác nhận để giao diện hiện nút
                event.data["pending_actions"] = [a.public() for a in _pending.list_for(x_user_id, session.id)]
            yield event.to_sse()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# -------------------------------------------------
# Human-in-the-loop: xác nhận / từ chối hành động ghi
# -------------------------------------------------
@app.get("/pending")
def pending(x_user_id: str | None = Header(default=None), x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    if not x_user_id:
        raise HTTPException(401, "Cần X-User-Id")
    return {"pending_actions": [a.public() for a in _pending.list_for(x_user_id)]}


@app.post("/confirm", dependencies=[Depends(rate_limit)])
def confirm(req: ConfirmRequest, x_user_id: str | None = Header(default=None), x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    if not WRITE_TOOLS:
        raise HTTPException(404, "Tính năng hành động ghi đang tắt")
    if not x_user_id:
        raise HTTPException(401, "Cần X-User-Id")
    action = _pending.take(req.action_id, x_user_id)   # dùng được đúng một lần; sai chủ hoặc hết hạn => None
    if action is None:
        raise HTTPException(404, "Không có yêu cầu này, hoặc đã hết hạn / đã xử lý")
    if not req.approve:
        return {"status": "rejected", "action_id": action.id}
    eng = engine()
    ctx = ToolContext(evidence=EvidenceStore(), settings=settings, today=date.today(), user_id=x_user_id, confirm=lambda *_: True)
    res = eng.registry.execute(ToolCall(f"confirm_{action.id}", action.tool, action.args), ctx)
    return {"status": "executed" if res.ok else "failed", "action_id": action.id, "result": res.content}


# Giao diện demo SSE (frontend/index.html)
if frontend_path.exists():
    app.mount("/", StaticFiles(directory=str(frontend_path), html=True), name="frontend")
