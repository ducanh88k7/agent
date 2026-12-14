# Test giao diện (tuỳ chọn)

Kiểm tra logic của `frontend/index.html` bằng trình duyệt giả lập (jsdom), với máy chủ SSE giả — không cần chạy server hay gọi Gemini.

    cd tests/js
    npm init -y && npm install jsdom
    node console_smoke.js        # kỳ vọng: CONSOLE SMOKE TEST: OK

Bài test kiểm tra: nút câu hỏi mẫu, chữ hiện dần (cả khi gói tin bị cắt giữa ký tự tiếng Việt), chú thích [S1],
timeline, huy hiệu route/chi phí/token, tái sử dụng session, link Langfuse, nút Xác nhận gọi /confirm, thông báo 429.
Bài test KHÔNG kiểm tra bố cục/màu sắc trên màn hình thật — phần đó cần mắt bạn nhìn.
