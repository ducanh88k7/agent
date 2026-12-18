# .env cho các thí nghiệm giảm số lời gọi LLM

Chép đè gói lên dự án rồi `python -m pytest -q`. Ghi đè: agent/planner.py, rag_eval.py, data/eval/rag_eval.jsonl (thêm 12 câu nhiều bước).
File mới: agent/fast_steps.py, scripts/ab_test.py, tests.

## Khối .env khuyến nghị (mốc đo)
    # --- Cố định cho MỌI lần đo (không đổi giữa các thí nghiệm) ---
    LLM_PROVIDER=gemini
    GEMINI_API_KEY=...                  # giữ nguyên
    MAIN_MODEL=gemini-3.1-flash-lite
    FAST_MODEL=gemini-3.1-flash-lite
    EMBEDDING_PROVIDER=gemini           # nếu thiếu dòng này, mặc định là "hash" (tìm kiếm kém)
    RERANKER=lexical
    VECTOR_STORE=pgvector               # giữ nguyên các dòng DB_*, DATABASE_URL, STUDENT_SOURCE
    LLM_RPM=13
    LLM_TIMEOUT_S=25                    # chỉ khi đã áp dụng bản vá timeout cho gemini_client.py
    TRACE_DIR=C:\Users\Admin\PycharmProjects\agentic-rag\runs
    # --- Ngân sách: nới để bản mốc không bị cắt giữa chừng ---
    TIMEOUT_S=240
    MAX_LLM_CALLS=30
    MAX_TOOL_CALLS=16
    # --- Tắt những thứ làm nhiễu phép đo ---
    CACHE_MODE=off
    ONLINE_EVAL_RATE=0
    LLM_FALLBACK_MODEL=
    # --- Biến của thí nghiệm (mặc định = hành vi cũ) ---
    STEP_MODE=react                     # react | auto
    CRITIC_MODE=auto                    # auto | off
    PARALLEL_STEPS=false

Không cần sửa .env giữa các thí nghiệm: scripts/ab_test.py ghi đè biến cho từng lần chạy (và ép CACHE_MODE=off, ONLINE_EVAL_RATE=0, LLM_FALLBACK_MODEL=).

## Chạy
    python scripts\ab_test.py --tags plan --limit 3 --a STEP_MODE=react --b STEP_MODE=auto      # thử nhanh
    python scripts\ab_test.py --tags plan --a STEP_MODE=react --b STEP_MODE=auto --open           # đủ 15 câu plan
    python scripts\ab_test.py --tags plan --a STEP_MODE=react --b STEP_MODE=auto CRITIC_MODE=off
    python scripts\ab_test.py --tags plan --a STEP_MODE=auto --b STEP_MODE=auto PARALLEL_STEPS=true
