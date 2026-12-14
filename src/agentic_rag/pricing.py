"""Ước tính chi phí mỗi câu hỏi (USD) từ số token và bảng giá theo model.

Giá tính theo USD cho 1 triệu token (đầu vào, đầu ra). Đây là GIÁ THAM KHẢO của gói trả phí; dùng free tier thì bạn không bị tính tiền,
nhưng con số vẫn có ích để so sánh "câu nào tốn hơn" và ước lượng khi lên gói trả phí.
Đối chiếu lại với trang giá của nhà cung cấp, hoặc ghi đè bằng biến môi trường:
    MODEL_PRICES='{"gemini-3.1-flash-lite": [0.25, 1.5], "gemini-2.5-flash": [0.3, 2.5]}'
"""
from __future__ import annotations

import json
import os

DEFAULT_PRICES: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),  # suy ra từ chi phí Langfuse hiển thị cho model này
}


def _prices() -> dict[str, tuple[float, float]]:
    prices = dict(DEFAULT_PRICES)
    raw = os.getenv("MODEL_PRICES", "").strip()
    if raw:
        try:
            for k, v in json.loads(raw).items():
                prices[str(k)] = (float(v[0]), float(v[1]))
        except (ValueError, TypeError, IndexError, AttributeError):
            pass  # cấu hình sai thì bỏ qua, dùng bảng mặc định
    return prices


def price_of(model: str) -> tuple[float, float] | None:
    """Khớp tên model theo tiền tố dài nhất (vd 'gemini-3.1-flash-lite-preview' khớp 'gemini-3.1-flash-lite')."""
    best = None
    for name, p in _prices().items():
        if model.startswith(name) and (best is None or len(name) > len(best[0])):
            best = (name, p)
    return best[1] if best else None


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """USD cho một lời gọi; None nếu không biết giá của model đó."""
    p = price_of(model or "")
    if p is None:
        return None
    return (input_tokens * p[0] + output_tokens * p[1]) / 1_000_000
