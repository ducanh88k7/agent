"""Tracer: ghi lại mọi bước (route, LLM, tool, plan, critic...) để debug agent. Không có trace thì gần như không debug được.

Tương thích với Langfuse v2 (API cũ trace/span) và v3/v4 (OpenTelemetry native).
Cơ chế: thử import theo kiểu v2, nếu không khả dụng thì dùng OTel spans (v3/v4),
nếu cả hai đều không có thì chạy offline (chỉ ghi file).
"""
from __future__ import annotations

import json
import hashlib
import re
import threading
import time
import uuid
import os
from pathlib import Path
from contextlib import contextmanager

# --- Phát hiện phiên bản Langfuse ------------------------------------------
_LANGFUSE_V2 = False   # Langfuse < 3  (API trace/span)
_LANGFUSE_V3 = False   # Langfuse >= 3 (OpenTelemetry native)
Langfuse = None

try:
    import langfuse as _lf_mod
    _lf_ver = tuple(int(x) for x in _lf_mod.__version__.split(".")[:2])
    if _lf_ver >= (3, 0):
        from langfuse import Langfuse as _Lf          # v3/v4
        Langfuse = _Lf
        _LANGFUSE_V3 = True
    else:
        from langfuse import Langfuse as _Lf          # v2
        Langfuse = _Lf
        _LANGFUSE_V2 = True
except Exception:
    pass


# kind của sự kiện -> loại observation hiển thị trong Langfuse
_MAX_IO = 8000  # cắt bớt nội dung câu hỏi/trả lời gửi lên Langfuse


def content_enabled() -> bool:
    """TRACE_CONTENT=1 mới ghi/gửi nội dung (câu hỏi, trả lời, prompt, kết quả tool). Mặc định TẮT để bảo vệ dữ liệu."""
    return os.getenv("TRACE_CONTENT", "0").strip().lower() in ("1", "true", "yes", "on")


def llm_io_enabled() -> bool:
    """TRACE_LLM_IO=1 mới gửi prompt/phản hồi LLM. Mặc định TẮT; chỉ bật khi TRACE_CONTENT cũng bật."""
    return content_enabled() and os.getenv("TRACE_LLM_IO", "0").strip().lower() in ("1", "true", "yes", "on")


def _clip(obj, n: int | None = None, depth: int = 0):
    """Cắt gọn để gửi lên Langfuse: chuỗi dài bị cắt, list/dict giới hạn kích thước, kiểu lạ chuyển thành chuỗi."""
    n = n or int(os.getenv("TRACE_IO_MAX", "4000") or 4000)
    if isinstance(obj, str):
        return obj if len(obj) <= n else obj[:n] + f"… [đã cắt, còn {len(obj) - n} ký tự]"
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, dict) and depth < 4:
        return {str(k): _clip(v, n, depth + 1) for k, v in list(obj.items())[:40]}
    if isinstance(obj, (list, tuple)) and depth < 4:
        return [_clip(v, n, depth + 1) for v in list(obj)[:30]]
    return _clip(str(obj), n, depth)


# Các trường mang NỘI DUNG (câu hỏi, kết quả tool, đáp án...): chỉ hiện ở Input/Output của span, không lặp lại trong metadata.
# Nhờ vậy TRACE_CONTENT=0 tắt được nội dung thật sự (metadata chỉ còn số liệu).
_CONTENT_KEYS = {"tool": ("args", "result"), "step": ("answer",), "plan": ("steps", "note", "replan"), "retrieve": ("query",),
                 "route": ("standalone", "reason"), "critic": ("issues", "feedback", "note"),
                 "llm_call": ("input", "output"), "llm": ("input", "output"), "error": ("message",)}


def _default_io(kind: str, data: dict):
    """Input/Output mặc định của từng loại span, lấy từ chính các trường sự kiện (nơi gọi không cần sửa)."""
    if kind == "tool":
        return data.get("args"), data.get("result")
    if kind == "retrieve":
        top = [{"id": r[0], "diem": r[1]} for r in (data.get("reranked") or [])[:5] if isinstance(r, (list, tuple)) and len(r) >= 2]
        return data.get("query"), {"tim_duoc": data.get("found"), "diem_tot_nhat": data.get("best"), "top": top}
    if kind == "route":
        return data.get("standalone"), {k: data.get(k) for k in ("route", "reason", "confidence", "source") if data.get(k) is not None}
    if kind == "plan":
        return None, (data.get("steps") or {k: data.get(k) for k in ("note", "replan") if data.get(k)})
    if kind == "step":
        return f"bước {data.get('id')}", data.get("answer")
    if kind == "critic":
        return None, {k: data.get(k) for k in ("verdict", "grounded", "complete", "issues", "action", "note") if k in data}
    if kind == "check":
        return None, {k: data.get(k) for k in ("attempt", "citation_issues", "critic") if k in data}
    if kind == "cache":
        return None, {k: data.get(k) for k in ("cache_kind", "original_route", "score", "hit") if k in data}
    if kind == "error":
        return None, data.get("message")
    return None, None

_LF_TYPES = {"llm": "generation", "llm_call": "generation", "tool": "tool", "retrieve": "retriever"}


class Tracer:
    def __init__(self, verbose: bool = False, sink_dir: str | None = None, trace_id: str | None = None):
        self.trace_id = trace_id or uuid.uuid4().hex[:12]
        self.verbose, self.sink_dir = verbose, sink_dir
        self.events: list[dict] = []
        self._t0 = time.monotonic()
        self._lock = threading.Lock()
        self._root = None  # span gốc của trace (v3/v4)
        self._last_t = 0.0  # mốc thời gian của sự kiện trước, để tính dt
        self._usage_lock = threading.Lock()
        self.llm_calls, self.tokens_in, self.tokens_out = 0, 0, 0   # cộng dồn MỌI lời gọi LLM của request này
        self.cost_usd: float | None = None                          # None = chưa biết giá model nào
        self.usage_estimated = False                                # True nếu có lời gọi stream phải ước lượng token
        self._seq = 0                  # số thứ tự sự kiện
        self._cur_group: str | None = None   # nhóm của lời gọi LLM gần nhất (để gán tool về đúng bước)
        self._identity: dict = {}      # user_id / session_id / tags của trace
        self.lf_trace_id: str | None = None                         # id của trace trên Langfuse (dùng để mở đúng trace từ giao diện)

        has_keys = bool(
            Langfuse is not None
            and os.getenv("LANGFUSE_PUBLIC_KEY")
            and os.getenv("LANGFUSE_SECRET_KEY")
        )

        if _LANGFUSE_V2 and has_keys:
            # --- v2: API trace/span truyền thống ---
            try:
                self.langfuse = Langfuse()
                self.trace = self.langfuse.trace(name="agentic_rag", id=self.trace_id)
                self.lf_trace_id = self.trace_id  # v2: id trace trên Langfuse chính là id của mình
            except Exception:
                self.langfuse = None
                self.trace = None
        elif _LANGFUSE_V3 and has_keys:
            # --- v3/v4: dùng API gốc của Langfuse để mọi bước nằm chung MỘT trace ---
            try:
                self.langfuse = Langfuse()
                lf_trace_id = self.langfuse.create_trace_id(seed=self.trace_id)  # id 32 ký tự hex, suy ra từ trace_id của mình
                self._root = self.langfuse.start_observation(
                    trace_context={"trace_id": lf_trace_id}, name="agentic_rag", as_type="span",
                    metadata={"trace_id": self.trace_id})
                self.lf_trace_id = lf_trace_id
                self.trace = True  # sentinel: langfuse đã sẵn sàng
            except Exception:
                self.langfuse = None
                self.trace = None
                self._root = None
        else:
            self.langfuse = None
            self.trace = None

    # -------------------------------------------------------------------------
    def _describe(self, kind: str, data: dict, seq: int) -> tuple[str, dict]:
        """Tên span dễ đọc + metadata giải thích (vai trò, nhóm/bước, vòng ReAct...) để khỏi phải bấm vào từng span."""
        meta: dict = {"kind": kind, "thu_tu": seq}
        name = kind
        if kind in ("llm_call", "llm"):
            from .trace_view import classify
            group, desc = classify({"kind": kind, **data})
            self._cur_group = group
            meta.update(vai_tro=desc, nhom=group)
            label = data.get("label") or ""
            m = re.match(r"^(agent|step:[^#]+)#(\d+|final)$", label)
            if m:
                meta["vong"] = m.group(2)
            name = f"llm_call · {label if m else group}"
            if data.get("ms") and data.get("tokens_out"):
                meta["token_ra_moi_giay"] = round(data["tokens_out"] / (data["ms"] / 1000), 1)
        elif kind == "tool":
            meta.update(nhom=self._cur_group, vai_tro=f"Chạy tool {data.get('name')}" + (" (LỖI)" if data.get("ok") is False else ""))
            name = f"tool · {data.get('name')}"
        elif kind == "route":
            meta["vai_tro"] = "Kết quả định tuyến câu hỏi"
            name = f"route · {data.get('route')}"
        elif kind == "plan":
            n = len(data.get("steps") or [])
            meta["vai_tro"] = "Kế hoạch các bước"
            name = f"plan · {n} bước" if n else "plan"
        elif kind == "step":
            meta["vai_tro"] = "Một bước của kế hoạch đã xong"
            name = f"step · {data.get('id')} · {data.get('status')}"
            self._cur_group = None
        elif kind == "retrieve":
            meta["vai_tro"] = "Tìm tài liệu"
            name = f"retrieve · {data.get('found')} đoạn"
        elif kind == "critic":
            name = ("critic · " + str(data.get("verdict") or data.get("action") or "")).rstrip(" ·")
        elif kind == "check":
            name = f"check · lượt {data.get('attempt')}"
        elif kind == "cache":
            name = "cache · trúng"
        if os.getenv("TRACE_SPAN_NAMES", "detailed").strip().lower() == "plain":
            name = kind
        return name, meta

    def set_identity(self, user_id: str | None = None, session_id: str | None = None, tags: list[str] | None = None) -> None:
        """Gắn người dùng/phiên/tag cho trace: Langfuse sẽ gom theo mục Users và Sessions, và lọc được theo tag."""
        # Mã giả ổn định giúp nhóm trace mà không gửi định danh gốc ra dịch vụ ngoài.
        def pseudonym(value: str) -> str:
            return hashlib.sha256(("campusops-trace:" + value).encode("utf-8")).hexdigest()[:20]

        self._identity = {k: pseudonym(v) if k in ("user_id", "session_id") else v
                          for k, v in (("user_id", user_id), ("session_id", session_id), ("tags", tags)) if v}
        if _LANGFUSE_V2 and self.trace is not None and self._identity:
            try:
                self.trace.update(**self._identity)
            except Exception:
                pass

    def _make_child(self, **kw):
        """Tạo span con; mang theo user/session/tag nếu có (propagate_attributes của Langfuse v3/v4)."""
        ident = {k: v for k, v in self._identity.items() if k in ("user_id", "session_id", "tags")}
        if ident:
            try:
                from langfuse import propagate_attributes
                with propagate_attributes(**ident):
                    return self._root.start_observation(**kw)
            except ImportError:
                pass
        return self._root.start_observation(**kw)

    _RE_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    _RE_PHONE = re.compile(r"(?<!\d)(?:\+?84|0)(?:\d[ .-]?){8,10}\d(?!\d)")
    _RE_BEARER = re.compile(r"(?i)Bearer\s+[A-Za-z0-9._\-]{4,}")

    @staticmethod
    def _redact_text(text: str) -> str:
        if not text:
            return text
        redacted = str(text)
        redacted = re.sub(r"\bSV\d{3,}\b", "<redacted-student-id>", redacted, flags=re.I)
        redacted = Tracer._RE_EMAIL.sub("<redacted-email>", redacted)
        redacted = Tracer._RE_PHONE.sub("<redacted-phone>", redacted)
        redacted = Tracer._RE_BEARER.sub("Bearer <redacted>", redacted)
        redacted = re.sub(r"\b(sk|rk|pk|ghp|gho|ghu|ghs|glpat|xox[baprs]-|AIza)[A-Za-z0-9_\-]{8,}\b", "<redacted-secret>", redacted)
        redacted = re.sub(
            r"(?i)\b(api[_-]?key|secret|password|passwd|pwd|token|access[_-]?token|private[_-]?key)\b\s*[:=]\s*([^\s,;\"']+)",
            lambda m: f"{m.group(1)}=<redacted>",
            redacted,
        )
        redacted = re.sub(r"(?i)\bBearer\s+<redacted>\s+\S+", "Bearer <redacted>", redacted)
        return redacted

    @classmethod
    def _redact_obj(cls, obj, depth: int = 0):
        if depth > 5:
            return "<redacted-depth>"
        if isinstance(obj, str):
            return cls._redact_text(obj)
        if obj is None or isinstance(obj, (bool, int, float)):
            return obj
        if isinstance(obj, dict):
            redacted = {}
            telemetry_token_keys = {
                "tokens_in", "tokens_out", "input_tokens", "output_tokens", "total_tokens", "token_count",
                "max_total_tokens", "max_output_tokens", "token_ra_moi_giay", "tokens_per_second",
                "prompt_tokens", "completion_tokens", "usage_tokens",
            }
            for k, v in obj.items():
                ks = str(k).lower()
                is_secret = (ks in {"student_id", "user_id", "session_id"}
                             or any(x in ks for x in ("password", "secret", "api_key", "apikey", "authorization")))
                if not is_secret and "token" in ks:
                    # Redact secret tokens/credentials, but keep telemetry counters like tokens_in/out.
                    is_secret = not (ks in telemetry_token_keys or ks.startswith("tokens_") or ks.endswith("_tokens"))
                if is_secret:
                    redacted[k] = "<redacted>"
                else:
                    redacted[k] = cls._redact_obj(v, depth + 1)
            return redacted
        if isinstance(obj, (list, tuple)):
            return [cls._redact_obj(v, depth + 1) for v in obj]
        return cls._redact_text(str(obj))

    @staticmethod
    def _sanitize_meta(meta: dict) -> dict:
        """Chỉ giữ metadata số/kỹ thuật an toàn; loại bỏ key có thể chứa nội dung nhạy cảm."""
        safe_keys = {"trace_id", "kind", "thu_tu", "t", "dt", "ms", "ttft_ms", "total_time_ms", "tokens_in", "tokens_out",
                     "input_tokens", "output_tokens", "llm_calls", "tool_calls", "cost_usd", "usage_estimated", "estimated",
                     "route", "cache", "cache_kind", "warnings_count", "warnings", "error", "ok", "status", "stop", "steps", "found", "best",
                     "retries", "fallback_model", "stream", "chunks", "json", "model", "label", "name", "vai_tro", "nhom",
                     "vong", "token_ra_moi_giay", "source", "action", "confidence"}
        out = {}
        for k, v in meta.items():
            if k not in safe_keys:
                continue
            if isinstance(v, str):
                out[k] = Tracer._redact_text(v)[:200]
            elif isinstance(v, (bool, int, float)) or v is None:
                out[k] = v
            elif isinstance(v, list):
                out[k] = [Tracer._redact_text(x)[:120] if isinstance(x, str) else x for x in v[:20] if isinstance(x, (str, int, float, bool)) or x is None]
            elif isinstance(v, dict):
                out[k] = {str(kk): (Tracer._redact_text(vv)[:120] if isinstance(vv, str) else vv)
                          for kk, vv in list(v.items())[:20] if isinstance(vv, (str, int, float, bool)) or vv is None}
        return out

    def event(self, kind: str, **data) -> None:
        """Ghi một sự kiện; nếu Langfuse đang chạy thì đẩy span lên cloud.

        Hai trường đặc biệt `input=` và `output=` KHÔNG vào metadata mà hiện ở tab Preview của span. Không truyền thì dùng mặc định
        suy ra từ chính sự kiện (tool: tham số/kết quả; retrieve: câu truy vấn/đoạn tìm được; step: đáp án của bước...).
        """
        inp, out = data.pop("input", None), data.pop("output", None)
        now = round(time.monotonic() - self._t0, 2)
        with self._lock:
            dt = round(now - self._last_t, 2)  # thời gian trôi qua kể từ sự kiện trước = thời gian của bước này
            self._last_t = now
            self._seq += 1
            seq = self._seq
        name, extra = self._describe(kind, data, seq)
        meta_data = {k: v for k, v in data.items() if k not in _CONTENT_KEYS.get(kind, ())}
        if not content_enabled() and isinstance(meta_data.get("error"), str):
            meta_data["error"] = meta_data["error"].split(":", 1)[0][:80]
        io_on = content_enabled() and (llm_io_enabled() or kind not in ("llm_call", "llm"))
        if io_on:
            di, do = _default_io(kind, data)
            inp, out = (inp if inp is not None else di), (out if out is not None else do)
        else:
            inp = out = None
        safe_data = self._redact_obj(data)
        if not content_enabled():
            # Giữ số liệu vận hành nhưng loại nội dung khỏi cả JSONL và bộ nhớ cục bộ.
            for key in _CONTENT_KEYS.get(kind, ()):
                safe_data.pop(key, None)
            if isinstance(safe_data.get("error"), str):
                safe_data["error"] = safe_data["error"].split(":", 1)[0][:80]
        safe_meta = self._sanitize_meta({**extra, **meta_data})
        if _LANGFUSE_V2 and self.trace is not None:
            try:
                kw2: dict = {"name": name, "metadata": safe_meta}
                if inp is not None:
                    kw2["input"] = _clip(self._redact_obj(inp))
                if out is not None:
                    kw2["output"] = _clip(self._redact_obj(out))
                span = self.trace.span(**kw2)
                span.end()
            except Exception:
                pass
        elif _LANGFUSE_V3 and self._root is not None:
            try:
                meta = json.loads(json.dumps({"t": now, "dt": dt, **safe_meta}, ensure_ascii=False, default=str))
                kw: dict = {"name": name, "as_type": _LF_TYPES.get(kind, "span"), "metadata": meta}
                if kind == "error":
                    kw["level"] = "ERROR"
                if kind in ("llm", "llm_call") and "tokens_in" in data:
                    kw["usage_details"] = {"input": int(data.get("tokens_in") or 0), "output": int(data.get("tokens_out") or 0)}
                if kind == "llm_call" and data.get("model"):
                    kw["model"] = str(data["model"])
                if inp is not None:
                    kw["input"] = _clip(self._redact_obj(inp))
                if out is not None:
                    kw["output"] = _clip(self._redact_obj(out))
                self._make_child(**kw).end()
            except Exception:
                pass

        ev = {"t": now, "kind": kind, **safe_data}
        with self._lock:
            self.events.append(ev)
        if self.verbose:
            print(self._fmt(ev), flush=True)

    @staticmethod
    def _fmt(ev: dict) -> str:
        d = {k: v for k, v in ev.items() if k not in ("t", "kind")}
        body = " ".join(
            f"{k}={json.dumps(v, ensure_ascii=False)[:160] if not isinstance(v, str) else v[:160]}"
            for k, v in d.items()
        )
        return f"  [{ev['t']:6.2f}s] {ev['kind'].upper():<8} {body}".replace("\n", " ")

    def add_usage(self, model: str, tokens_in: int, tokens_out: int, *, estimated: bool = False) -> float | None:
        """Cộng dồn token và chi phí của một lời gọi LLM. Trả về chi phí của lời gọi đó (None nếu chưa biết giá)."""
        from .pricing import estimate_cost
        c = estimate_cost(model, tokens_in, tokens_out)
        with self._usage_lock:
            self.llm_calls += 1
            self.tokens_in += tokens_in
            self.tokens_out += tokens_out
            self.usage_estimated = self.usage_estimated or estimated
            if c is not None:
                self.cost_usd = (self.cost_usd or 0.0) + c
        return c

    def usage_summary(self) -> dict:
        return {"llm_calls": self.llm_calls, "input_tokens": self.tokens_in, "output_tokens": self.tokens_out,
                "cost_usd": None if self.cost_usd is None else round(self.cost_usd, 6), "usage_estimated": self.usage_estimated}

    def _summary(self) -> dict:
        """Tóm tắt luồng chạy để hiện ngay ở span gốc: bao nhiêu lời gọi LLM theo vai trò, tool nào mấy lần, thời gian..."""
        from .trace_view import analyze
        a = analyze(self.events)
        llm = [e for e in self.events if e.get("kind") == "llm_call"]
        slowest = max(llm, key=lambda e: e.get("ms") or 0, default=None)
        return {"so_loi_goi_llm": a["llm_calls"], "so_lan_goi_tool": a["tool_calls"], "llm_theo_vai_tro": a["roles"],
                "tool_theo_ten": {k: v["n"] for k, v in a["tools"].items()}, "tong_giay_llm": round(a["llm_ms"] / 1000, 1),
                "tong_giay_tool": round(a["tool_ms"] / 1000, 1), "so_tool_goi_lap": len(a["duplicates"]),
                "tong_retry": sum(e.get("retries") or 0 for e in llm), "co_dung_model_du_phong": any(e.get("fallback_model") for e in llm),
                "loi_goi_cham_nhat": {"nhan": slowest.get("label"), "ms": slowest.get("ms")} if slowest else None}

    def set_meta(self, **meta) -> None:
        """Gắn metadata cho span gốc (route, chi phí, TTFT, tóm tắt luồng) và tag/user/session để lọc, so sánh trên Langfuse."""
        try:
            try:
                summary = {"luong": self._summary()}
            except Exception:
                summary = {}
            safe_input = {"trace_id": self.trace_id, **meta}
            if "warnings" in safe_input:
                safe_input["warnings_count"] = len(safe_input.pop("warnings") or [])
            data = self._sanitize_meta(safe_input)
            data["luong"] = summary.get("luong", {})
            data = json.loads(json.dumps(data, ensure_ascii=False, default=str))
            tags = list(self._identity.get("tags") or [])
            if meta.get("route"):
                tags.append(f"route:{meta['route']}")
            if meta.get("warnings"):
                tags.append("co_canh_bao")
            if _LANGFUSE_V3 and self._root is not None:
                self._root.update(metadata=data)
                otel = getattr(self._root, "_otel_span", None)   # gắn thuộc tính cấp trace trực tiếp lên span gốc
                if otel is not None:
                    if self._identity.get("user_id"):
                        otel.set_attribute("user.id", self._identity["user_id"])
                    if self._identity.get("session_id"):
                        otel.set_attribute("session.id", self._identity["session_id"])
                    if tags:
                        otel.set_attribute("langfuse.trace.tags", tags)
            elif _LANGFUSE_V2 and self.trace is not None:
                self.trace.update(metadata=data, tags=tags or None)
        except Exception:
            pass

    def set_io(self, input=None, output=None) -> None:
        """Gắn câu hỏi (input) / câu trả lời (output) lên trace để xem ngay trên Langfuse.

        Tắt bằng biến môi trường TRACE_CONTENT=0 (nội dung có thể chứa dữ liệu cá nhân và sẽ được gửi lên Langfuse Cloud).
        """
        if not content_enabled():
            return
        kw = {}
        if input is not None:
            kw["input"] = self._redact_text(str(input))[:_MAX_IO]
        if output is not None:
            kw["output"] = self._redact_text(str(output))[:_MAX_IO]
        if not kw:
            return
        try:
            if _LANGFUSE_V3 and self._root is not None:
                self._root.update(**kw)         # input/output của span gốc
                self._root.set_trace_io(**kw)   # input/output của cả trace (cột Input/Output ở danh sách Traces)
            elif _LANGFUSE_V2 and self.trace is not None:
                self.trace.update(**kw)
        except Exception:
            pass

    def flush(self) -> str | None:
        """Ghi file trace + đóng kết nối Langfuse."""
        # Ghi JSONL ra disk
        path: str | None = None
        if self.sink_dir:
            Path(self.sink_dir).mkdir(parents=True, exist_ok=True)
            p = Path(self.sink_dir) / f"{self.trace_id}.jsonl"
            with p.open("w", encoding="utf-8") as f:
                for ev in self.events:
                    # che nhạy cảm lần cuối trước khi ghi đĩa
                    f.write(json.dumps(self._redact_obj(ev), ensure_ascii=False, default=str) + "\n")
            path = str(p)

        # Đóng Langfuse
        if _LANGFUSE_V2 and self.trace is not None:
            try:
                self.trace.end()
            except Exception:
                pass
        if _LANGFUSE_V3 and self._root is not None:
            try:
                self._root.end()
            except Exception:
                pass
        if self.langfuse:
            try:
                self.langfuse.flush()
            except Exception:
                pass

        return path

    def count(self, kind: str) -> int:
        return sum(1 for e in self.events if e["kind"] == kind)
