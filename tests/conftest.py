import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
import jwt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "examples"))

from agentic_rag.config import Settings  # noqa: E402
from agentic_rag.factory import build_app  # noqa: E402
from agentic_rag.llm.mock import MockLLM  # noqa: E402
from agentic_rag.retrieval import build_pipeline  # noqa: E402


@pytest.fixture()
def auth_env(monkeypatch):
    secret = "unit-test-only-secret-not-for-production-0123456789"
    issuer, audience = "https://issuer.test", "campusops-test"
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("AUTH_MODE", "jwt")
    monkeypatch.setenv("AUTH_SECRET", secret)
    monkeypatch.setenv("AUTH_ISSUER", issuer)
    monkeypatch.setenv("AUTH_AUDIENCE", audience)
    monkeypatch.setenv("RBAC_ROLE_BINDINGS", '{"SV001":["student"],"SV002":["student"],"SV999":["student"]}')
    return {"secret": secret, "issuer": issuer, "audience": audience}


@pytest.fixture()
def bearer_headers(auth_env):
    def _headers(sub="SV001", **overrides):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        claims = {"sub": sub, "iss": auth_env["issuer"], "aud": auth_env["audience"],
                  "iat": now, "exp": now + timedelta(minutes=5)}
        claims.update(overrides)
        return {"Authorization": "Bearer " + jwt.encode(claims, auth_env["secret"], algorithm="HS256")}
    return _headers


@pytest.fixture()
def settings(tmp_path):
    return replace(Settings.from_env(), llm_provider="mock", embedding_provider="hash", embedding_model="hash", vector_store="memory",
                   student_source="json", session_store="memory",
                   reranker="lexical", rerank_threshold=None, index_dir=str(tmp_path / "idx"), trace_dir=str(tmp_path / "runs"),
                   docs_dir=str(ROOT / "data/docs"), students_path=str(ROOT / "data/students.json"), today="2026-12-20")


@pytest.fixture()
def pipeline(settings):
    pipeline = build_pipeline(settings)
    pipeline.ingest_dir(settings.docs_dir)
    return pipeline


@pytest.fixture(autouse=True)
def disable_provider_rpm_wait_in_unit_tests(monkeypatch):
    """Mocks should not spin against a real provider's RPM window loaded from .env."""
    monkeypatch.setenv("LLM_RPM", "0")


@pytest.fixture()
def make_app(settings, pipeline):
    def _make(script, **over):
        llm = MockLLM(script)
        s = replace(settings, **over) if over else settings
        return build_app(s, llm=llm, pipeline=pipeline), llm
    return _make
