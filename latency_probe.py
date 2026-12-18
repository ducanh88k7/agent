"""Đo độ trễ Gemini BÊN TRONG container, với đúng kiểu request mà router/trả lời của ứng dụng gửi.
Chạy:  Get-Content latency_probe.py -Raw | docker compose exec -T api python -
"""
import logging
import time

# httpx ghi một dòng cho mỗi HTTP request kèm giờ => thấy được request nào mất bao lâu, có bị gửi lại không
logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")
logging.getLogger("httpx").setLevel(logging.INFO)

from google.genai import types

from agentic_rag.agent import prompts
from agentic_rag.config import Settings
from agentic_rag.llm import make_llm
from agentic_rag.llm.base import complete_json

s = Settings.from_env()
llm = make_llm(s, fast=True)
client = llm.client
model = s.fast_model
system = prompts.router_system("- search_documents: tìm trong tài liệu quy chế", s.domain)
question = "Latest user message: Hạn nộp đơn bảo lưu là khi nào?"
print(f"model={model} | system≈{len(system)} ký tự | MAIN={s.main_model} FAST={s.fast_model}\n")


def timed(name, fn):
    t = time.time()
    try:
        out = fn()
        print(f"{name:<44} {time.time() - t:6.1f}s  {out}")
    except Exception as e:  # noqa: BLE001
        print(f"{name:<44} {time.time() - t:6.1f}s  LỖI {type(e).__name__}: {str(e)[:140]}")


def raw(system_instruction=None, thinking=None, json_mode=True):
    cfg = {"max_output_tokens": 400, "temperature": 0.0}
    if system_instruction:
        cfg["system_instruction"] = system_instruction
    if json_mode:
        cfg["response_mime_type"] = "application/json"
    if thinking:
        cfg["thinking_config"] = types.ThinkingConfig(thinking_level=thinking)
    r = client.models.generate_content(model=model, contents=question, config=types.GenerateContentConfig(**cfg))
    u = r.usage_metadata
    return f"in={u.prompt_token_count} out={u.candidates_token_count} thoughts={getattr(u, 'thoughts_token_count', None)}"


def via_app():
    data, usage = complete_json(llm, system=system, prompt=question, history=[], model=model, max_tokens=400)
    return f"route={data.get('route')} in={usage.input_tokens} out={usage.output_tokens}"


def stream_first_chunk():
    t = time.time()
    first = None
    for ch in client.models.generate_content_stream(model=s.main_model, contents="Hạn nộp đơn bảo lưu là khi nào? Trả lời ngắn.",
                                                    config=types.GenerateContentConfig(max_output_tokens=300)):
        if getattr(ch, "text", None) and first is None:
            first = time.time() - t
    return f"chữ đầu sau {first:.1f}s" if first is not None else "không có chữ"


timed("1. SDK thô, system prompt của router + JSON", lambda: raw(system))
timed("2. cùng request, lần 2", lambda: raw(system))
timed("3. qua GeminiClient của ứng dụng (như router)", via_app)
timed("4. SDK thô, KHÔNG có system prompt", lambda: raw(None))
timed("5. SDK thô, system + thinking_level=minimal", lambda: raw(system, thinking="minimal"))
timed("6. stream (model chính), đo chữ đầu tiên", stream_first_chunk)