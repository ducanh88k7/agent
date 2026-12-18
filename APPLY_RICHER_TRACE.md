# Gói trace giàu thông tin hơn — cách áp dụng

Giải nén đè lên dự án (đã cài các gói trước). Ghi đè: observability.py, llm/traced.py, agent/orchestrator.py, rag_eval.py.
File mới: src/agentic_rag/online_eval.py, tests/test_trace_enrichment.py, tests/test_online_eval.py.

    python -m pytest -q                      # kỳ vọng: tất cả qua
    docker compose up -d --build api         # hoặc chạy local

## Biến môi trường mới (tuỳ chọn)
| Biến | Mặc định | Tác dụng |
|---|---|---|
| TRACE_LLM_IO | 1 | 0 = không gửi prompt/phản hồi của từng lời gọi LLM lên Langfuse (prompt chứa cả tài liệu và dữ liệu sinh viên) |
| TRACE_CONTENT | 1 | 0 = không gửi bất kỳ nội dung nào (câu hỏi, trả lời, prompt, kết quả tool); chỉ còn số liệu |
| TRACE_IO_MAX | 4000 | Số ký tự tối đa mỗi trường input/output của span con (root: 8000) |
| TRACE_SPAN_NAMES | detailed | plain = quay về tên cũ (llm_call, tool, route...) |
| ONLINE_EVAL_RATE | 0 (tắt) | Tỉ lệ lượt hỏi thật được chấm Faithfulness/Answer Relevancy/Context Precision (vd 0.1) |
| ONLINE_EVAL_MODEL | FAST_MODEL | Model làm giám khảo cho chấm điểm nền |
