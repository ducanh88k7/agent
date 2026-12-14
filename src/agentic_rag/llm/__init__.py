from .base import LLMClient, LLMError, LLMResponse, Message, ToolCall, ToolSpec, Usage, complete_json, extract_json

__all__ = ["LLMClient", "LLMError", "LLMResponse", "Message", "ToolCall", "ToolSpec", "Usage", "complete_json", "extract_json", "make_llm"]


def make_llm(settings, *, fast: bool = False):
    """Tạo client theo cấu hình. fast=True dùng model rẻ cho router/critic.
    Nếu đặt LLM_FALLBACK_MODEL thì bọc thêm lớp tự chuyển model dự phòng khi gặp lỗi tạm thời."""
    import os
    model = settings.fast_model if fast else settings.main_model
    if settings.llm_provider == "gemini":
        from .gemini_client import GeminiClient
        client = GeminiClient(default_model=model)
    elif settings.llm_provider == "anthropic":
        from .anthropic_client import AnthropicClient
        client = AnthropicClient(default_model=model)
    elif settings.llm_provider == "mock":
        from .mock import MockLLM
        return MockLLM()
    else:
        raise ValueError(f"LLM_PROVIDER không hợp lệ: {settings.llm_provider}")
    fallback = os.getenv("LLM_FALLBACK_MODEL", "").strip()
    if fallback:
        from .fallback import FallbackLLM
        client = FallbackLLM(client, fallback)
    return client
