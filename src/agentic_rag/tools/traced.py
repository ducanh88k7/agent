"""Bọc LLMClient: mỗi lần gọi LLM (router, planner, critic, ReAct, tổng hợp, direct...) thành một span `llm_call` trong trace.

Một bản TracedLLM chỉ dùng cho MỘT request (gắn với tracer của request đó), nên không có chuyện lẫn trace giữa các request.
"""
from __future__ import annotations

import json
import os
import time

from ..retry import last_retry_count
from ..observability import llm_io_enabled
from .fallback import last_fallback_model


def _prompt_view(system, messages, last: int = 12) -> dict:
    """Dạng gọn của prompt để hiện ở tab Preview của span llm_call: system prompt + tối đa `last` tin nhắn cuối."""
    msgs = []
    for m in list(messages)[-last:]:
        d = {"role": getattr(m, "role", "?"), "content": getattr(m, "content", "") or ""}
        if getattr(m, "tool_calls", None):
            d["tool_calls"] = [c.name for c in m.tool_calls]
        if getattr(m, "tool_name", None):
            d["tool_name"] = m.tool_name
        msgs.append(d)
    out = {"system": system or "", "messages": msgs}
    if len(messages) > last:
        out["bo_qua_tin_nhan_cu"] = len(messages) - last
    return out


def _chars_per_token() -> float:
    try:
        return max(1.0, float(os.getenv("CHARS_PER_TOKEN", "2.8")))
    except ValueError:
        return 2.8


def _input_chars(system, messages) -> int:
    chars = len(system or "")
    for message in messages:
        chars += len(getattr(message, "content", "") or "")
        for call in getattr(message, "tool_calls", None) or ():
            chars += len(getattr(call, "name", "") or "")
            args = getattr(call, "arguments", None)
            chars += len(json.dumps(args, ensure_ascii=False, default=str)) if args is not None else 0
    return chars


def _estimate_tokens(system, messages, output: str = "") -> tuple[int, int]:
    """Ước lượng thô khi provider không trả usage; không thay cho tokenizer của model."""
    cpt = _chars_per_token()
    return int(_input_chars(system, messages) / cpt), int(len(output) / cpt)


class TracedLLM:
    def __init__(self, inner, tracer, budget=None):
        self._inner, self._tracer, self._budget = inner, tracer, budget

    def __getattr__(self, name):  # name, default_model, ... đi thẳng xuống client thật
        return getattr(self._inner, name)

    def _record(self, kw: dict, label, t0: float, **extra) -> None:
        model = kw.get("model") or getattr(self._inner, "default_model", "")
        if not label:
            label = "unlabeled"
        self._tracer.event("llm_call", label=label, model=model, ms=int((time.monotonic() - t0) * 1000),
                           json=bool(kw.get("json_mode")), **extra)

    def chat(self, messages, *, trace_label=None, **kw):
        t0 = time.monotonic()
        io = {"input": _prompt_view(kw.get("system"), messages)} if llm_io_enabled() else {}
        if self._budget is not None and self._budget.llm_exhausted():
            raise RuntimeError(f"LLM budget exhausted: {self._budget.llm_exhausted()}")
        try:
            resp = self._inner.chat(messages, **kw)
        except Exception as e:  # noqa: BLE001
            from .base import Usage

            tin, _ = _estimate_tokens(kw.get("system"), messages)
            retries = last_retry_count()
            failed_usage = Usage(input_tokens=tin, calls=max(1, retries + 1))
            if self._budget is not None:
                self._budget.charge_llm(failed_usage)
            model = kw.get("model") or getattr(self._inner, "default_model", "")
            self._tracer.add_usage(model, tin, 0, estimated=True)
            self._record(kw, trace_label, t0, tokens_in=tin, tokens_out=0, estimated=True,
                         retries=retries, error=f"{type(e).__name__}: {e}"[:200], **io)
            raise
        if io:
            io["output"] = {"text": resp.text, "tool_calls": [{"name": c.name, "arguments": c.arguments} for c in resp.tool_calls]}
        u = resp.usage
        if u is None:
            from .base import Usage
            u = Usage(calls=1)
            resp.usage = u
        tin, tout = int(getattr(u, "input_tokens", 0) or 0), int(getattr(u, "output_tokens", 0) or 0)
        estimated = tin == 0 and tout == 0
        if estimated:
            tool_output = "".join(c.name + json.dumps(c.arguments, ensure_ascii=False, default=str) for c in resp.tool_calls)
            tin, tout = _estimate_tokens(kw.get("system"), messages, (resp.text or "") + tool_output)
            u.input_tokens, u.output_tokens = tin, tout
        retries = last_retry_count()
        u.calls = max(int(getattr(u, "calls", 0) or 0), retries + 1)
        if self._budget is not None:
            self._budget.charge_llm(u)  # ghi nhận usage thực tế để Budget/usage thống nhất ở cả streaming
        fb = last_fallback_model()   # != None nghĩa là lời gọi này đã phải chuyển sang model dự phòng
        model = fb or kw.get("model") or getattr(self._inner, "default_model", "")
        cost = self._tracer.add_usage(model, tin, tout, estimated=estimated)
        extra = {"fallback_model": fb} if fb else {}
        self._record(kw, trace_label, t0, tokens_in=tin, tokens_out=tout, cost_usd=cost,
                     tool_calls=[c.name for c in resp.tool_calls], retries=retries, estimated=estimated, **extra, **io)
        return resp

    def chat_stream(self, messages, **kw):
        t0 = time.monotonic()
        if self._budget is not None and self._budget.llm_exhausted():
            raise RuntimeError(f"LLM budget exhausted: {self._budget.llm_exhausted()}")
        io_on = llm_io_enabled()

        def wrapped():
            first_ms, chunks, err, out_chars, out_text = None, 0, None, 0, ""
            cpt = _chars_per_token()
            in_chars = _input_chars(kw.get("system"), messages)
            try:
                gen = self._inner.chat_stream(messages, **kw)
                for chunk in gen:
                    if self._budget is not None:
                        if time.monotonic() > self._budget.deadline:
                            raise TimeoutError("LLM stream exceeded request timeout")
                        if self._budget.tokens + int((in_chars + out_chars + len(chunk)) / cpt) >= self._budget.max_tokens:
                            raise RuntimeError("LLM stream reached token budget")
                    if first_ms is None:
                        first_ms = int((time.monotonic() - t0) * 1000)
                    chunks += 1
                    out_chars += len(chunk)
                    if io_on and len(out_text) < 6000:
                        out_text += chunk
                    yield chunk
            except Exception as e:  # noqa: BLE001
                err = f"{type(e).__name__}: {e}"[:200]
                raise
            finally:
                from ..llm.base import Usage

                tin, tout = int(in_chars / cpt), int(out_chars / cpt)   # stream không trả usage => ước lượng theo ký tự
                if self._budget is not None:
                    self._budget.charge_llm(Usage(input_tokens=tin, output_tokens=tout, calls=1))  # ước lượng, để Budget vẫn có trần
                model = kw.get("model") or getattr(self._inner, "default_model", "")
                cost = self._tracer.add_usage(model, tin, tout, estimated=True)
                extra = {"stream": True, "chunks": chunks, "ttft_ms": first_ms, "tokens_in": tin, "tokens_out": tout,
                         "cost_usd": cost, "estimated": True}
                if io_on:
                    extra["input"], extra["output"] = _prompt_view(kw.get("system"), messages), {"text": out_text}
                if err:
                    extra["error"] = err
                self._record(kw, None, t0, **extra)

        return wrapped()
