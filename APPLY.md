# Bộ nâng cấp agentic-rag — cách áp dụng

Giải nén ĐÈ lên thư mục dự án (giữ nguyên cấu trúc thư mục). Các file đã có trong dự án mà bộ này ghi đè
(chỉ chứa các sửa mình đã hướng dẫn trước đó + phần mới; nếu bạn từng tự sửa thêm những file này, hãy so sánh bằng diff trước):

    src/agentic_rag/observability.py   llm/traced.py   llm/__init__.py   agent/memory.py
    agent/orchestrator.py   tools/base.py   app.py   cli.py   evaluation.py

KHÔNG ghi đè: retry.py, llm/base.py, llm/gemini_client.py, agent/react.py (bạn đã sửa theo hướng dẫn trước).

Sau khi chép:
    python -m pytest -q                      # kỳ vọng: tất cả qua (test cần PostgreSQL sẽ tự bỏ qua)
    docker compose up -d --build api

Việc thủ công còn lại: thêm dòng `.env` và `.env.*` vào cuối `.dockerignore` (để khoá API không bị đóng vào image).

## Biến môi trường mới (đều tuỳ chọn, mặc định giữ hành vi cũ)

| Biến | Mặc định | Tác dụng |
|---|---|---|
| CACHE_MODE | off | off / exact / semantic — cache câu trả lời |
| CACHE_TTL_S, CACHE_MAX_ITEMS | 21600, 500 | Hạn dùng và số mục tối đa của cache |
| CACHE_SEMANTIC_THRESHOLD | 0.95 | Ngưỡng giống nhau để coi là cùng câu hỏi (chỉ mode semantic) |
| LLM_FALLBACK_MODEL | (trống) | Model dự phòng khi model chính lỗi tạm thời (503/429/timeout) sau khi hết retry |
| HISTORY_TOKEN_BUDGET | 1500 | Vượt ngưỡng này thì nén các lượt cũ thành tóm tắt; 0 = tắt |
| MODEL_PRICES | (bảng sẵn có) | Ghi đè giá: '{"ten-model": [giá_vào, giá_ra]}' (USD / 1 triệu token) |
| CHARS_PER_TOKEN | 2.8 | Hệ số ước lượng token cho lời gọi stream |
| API_RATE_LIMIT_PER_MIN, API_RATE_LIMIT_BURST | 0 (tắt) | Giới hạn request vào API theo người gọi |
| TRUST_PROXY | 0 | 1 khi chạy sau Caddy/Nginx để lấy IP thật |
| CORS_ORIGINS | * | Danh sách origin cho phép, cách nhau bằng dấu phẩy |
| API_WRITE_TOOLS | 0 | 1 = bật tool ghi qua API, có bước xác nhận (POST /confirm) |
| CONFIRM_TTL_S | 600 | Thời gian chờ xác nhận hết hạn |

## Lệnh mới

    python -m agentic_rag.cli eval-rag [--limit 5] [--tags rag,plan] [--judge-model X] [--langfuse]
    python scripts/bench.py --url http://localhost:8000 --n 12 --concurrency 1 3 --file data/eval/rag_eval.jsonl
