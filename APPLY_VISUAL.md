# Gói giao diện trực quan — cách áp dụng

Giải nén đè lên thư mục dự án (đã cài gói `agentic-rag-upgrade` trước đó). Ghi đè:
    frontend/index.html                      (giao diện chat thử nghiệm mới — thay cái cũ)
    src/agentic_rag/rag_eval.py  cli.py  observability.py  agent/orchestrator.py   (thêm vài dòng, xem README)
File mới: src/agentic_rag/eval_report.py, src/agentic_rag/trace_view.py, tests/test_eval_report.py, tests/test_trace_view.py, tests/js/*

Sau khi chép:
    python -m pytest -q
    docker compose up -d --build api       # index.html được đóng vào image, nên phải --build (hoặc chạy local: python -m agentic_rag.cli serve)
    mở http://localhost:8000

Báo cáo đánh giá dạng HTML:
    python -m agentic_rag.cli eval-rag --limit 5 --html --open
    python -m agentic_rag.cli eval-rag --limit 5 --html --open --baseline runs/eval/rag_eval_CU.json     # so sánh trước/sau
    python -m agentic_rag.eval_report runs/eval/rag_eval_XXXX.json --open                                # tạo lại từ file JSON có sẵn

Xem luồng chạy của một trace (mỗi lời gọi LLM làm gì, tool nào, mất bao lâu):
    python -m agentic_rag.cli trace <id>                  # <id> = trace_id 12 ký tự HOẶC id 32 ký tự ở tiêu đề trace trên Langfuse
    python -m agentic_rag.cli trace <trace_id> --raw      # JSON thô như trước
    (Windows PowerShell: chạy [Console]::OutputEncoding = [Text.Encoding]::UTF8 trước để tiếng Việt hiển thị đúng)
