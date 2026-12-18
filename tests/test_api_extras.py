import json

import pytest
from fastapi.testclient import TestClient

import agentic_rag.app as api
from agentic_rag.confirmations import PendingActions
from agentic_rag.factory import build_app
from agentic_rag.llm.mock import MockLLM, json_reply, reply, tool_calls
from agentic_rag.ratelimit import RateLimiter


def test_token_bucket_refills_over_time():
    t = [0.0]
    rl = RateLimiter(60, burst=2, clock=lambda: t[0])        # 1 request/giây, tối đa 2 liền nhau
    assert rl.check("a")[0] and rl.check("a")[0]
    ok, wait = rl.check("a")
    assert not ok and 0 < wait <= 1.0
    assert rl.check("b")[0]                                  # người gọi khác không bị ảnh hưởng
    t[0] = 1.1
    assert rl.check("a")[0]


def test_api_returns_429_with_retry_after(settings, monkeypatch, pipeline, bearer_headers):
    # Đồng hồ giả: /chat có thể mất >1s thật, làm token kịp nạp lại và request thứ 3 không bị chặn.
    t = [0.0]
    monkeypatch.setattr(api, "_engine", build_app(settings, llm=MockLLM([reply("Chào bạn!")] * 5), pipeline=pipeline))
    monkeypatch.setattr(api, "_rate_limiter", RateLimiter(60, burst=2, clock=lambda: t[0]))
    c = TestClient(api.app)
    h = bearer_headers("SV001")
    assert c.post("/chat", json={"message": "Xin chào"}, headers=h).status_code == 200
    assert c.post("/chat", json={"message": "Xin chào"}, headers=h).status_code == 200
    r = c.post("/chat", json={"message": "Xin chào"}, headers=h)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1 and r.json()["error"]["code"] == "HTTP_429"
    assert c.post("/chat", json={"message": "Xin chào"}, headers=bearer_headers("SV002")).status_code == 429
    assert c.get("/health").status_code == 200               # /health không bị giới hạn


@pytest.fixture()
def write_api(settings, monkeypatch, pipeline, bearer_headers):
    from dataclasses import replace
    s = replace(settings, enable_write_tools=True)
    route = json_reply({"route": "agent", "standalone_question": "Xin bảo lưu HK2 2026-2027", "reason": "t", "confidence": 0.9})
    llm = MockLLM([route,
                   tool_calls(("submit_leave_request", {"semester": "HK2 2026-2027", "reason": "ốm"})),
                   reply("Mình đã tạo yêu cầu, bạn vui lòng bấm Xác nhận để hoàn tất.")])
    monkeypatch.setattr(api, "WRITE_TOOLS", True)
    monkeypatch.setattr(api, "_pending", PendingActions())
    monkeypatch.setattr(api, "_engine", build_app(s, llm=llm, pipeline=pipeline))
    monkeypatch.setattr(api, "settings", s)
    return TestClient(api.app), s, bearer_headers


def test_write_tool_waits_for_confirmation_then_executes_once(write_api):
    c, s, bearer = write_api
    h = bearer("SV001")
    r = c.post("/chat", json={"message": "Em muốn xin bảo lưu HK2 2026-2027 vì ốm"}, headers=h).json()
    assert len(r["pending_actions"]) == 1 and r["pending_actions"][0]["tool"] == "submit_leave_request"
    aid = r["pending_actions"][0]["action_id"]
    import pathlib
    log = pathlib.Path(s.trace_dir) / "leave_requests.jsonl"
    assert not log.exists()                                                     # CHƯA thực hiện gì trước khi xác nhận
    assert c.post("/confirm", json={"action_id": aid}, headers=bearer("SV999")).status_code == 404
    ok = c.post("/confirm", json={"action_id": aid, "approve": True}, headers=h).json()
    assert ok["status"] == "executed" and "đơn bảo lưu" in ok["result"]
    assert json.loads(log.read_text(encoding="utf-8").splitlines()[0])["user"] == "SV001"
    assert c.post("/confirm", json={"action_id": aid}, headers=h).status_code == 404                        # chỉ dùng được một lần


def test_reject_does_not_execute(write_api):
    c, s, bearer = write_api
    h = bearer("SV001")
    aid = c.post("/chat", json={"message": "Em muốn xin bảo lưu HK2 2026-2027 vì ốm"}, headers=h).json()["pending_actions"][0]["action_id"]
    assert c.post("/confirm", json={"action_id": aid, "approve": False}, headers=h).json()["status"] == "rejected"
    import pathlib
    assert not (pathlib.Path(s.trace_dir) / "leave_requests.jsonl").exists()


def test_confirm_is_404_when_write_tools_are_off(settings, monkeypatch, pipeline, bearer_headers):
    monkeypatch.setattr(api, "WRITE_TOOLS", False)
    c = TestClient(api.app)
    assert c.post("/confirm", json={"action_id": "x"}, headers=bearer_headers("SV001")).status_code == 404


def test_pending_actions_expire():
    t = [0.0]
    p = PendingActions(ttl_s=10, clock=lambda: t[0])
    a = p.create("u", "s", "tool", {})
    t[0] = 11.0
    assert p.take(a.id, "u") is None
