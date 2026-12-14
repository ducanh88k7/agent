"""Nguồn hồ sơ sinh viên: JSON và PostgreSQL phải cho CÙNG kết quả.  PG_TEST_DSN=postgresql://postgres@localhost:5433/agentic_rag pytest"""
import json
import os
from dataclasses import replace
from datetime import date

import pytest

from agentic_rag.agent.evidence import EvidenceStore
from agentic_rag.llm.base import ToolCall
from agentic_rag.students import JsonStudentRepo, PgStudentRepo, load_students_to_pg, make_student_repo
from agentic_rag.tools import ToolContext, build_registry

DSN = os.getenv("PG_TEST_DSN")
JSON = "data/students.json"


def test_json_repo_basic():
    repo = JsonStudentRepo(JSON)
    assert repo.get("SV001")["major"] == "Công nghệ thông tin" and repo.get("SV999") is None


def test_unknown_source_is_rejected(settings):
    with pytest.raises(ValueError):
        make_student_repo(replace(settings, student_source="mongo"))


@pytest.fixture()
def pg(settings):
    psycopg = pytest.importorskip("psycopg", reason="psycopg not installed; install .[pg]")
    if not DSN:
        pytest.skip("PG_TEST_DSN not set; skipping PostgreSQL integration tests")
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("DROP TABLE IF EXISTS leave_history, students CASCADE")
    assert load_students_to_pg(DSN, JSON) == 2
    return PgStudentRepo(DSN)


def test_pg_repo_returns_same_record_as_json(pg):
    for sid in ("SV001", "SV002"):
        assert pg.get(sid) == JsonStudentRepo(JSON).get(sid)   # cùng khóa, cùng giá trị (kể cả gpa 3.35 và tổng bảo lưu)
    assert pg.get("SV999") is None


def test_loader_is_idempotent_and_updates(pg):
    import psycopg
    load_students_to_pg(DSN, JSON)                              # chạy lại không nhân đôi lịch sử bảo lưu
    assert pg.get("SV001")["total_leave_semesters"] == 1
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("UPDATE students SET gpa_semester = 1.00 WHERE student_id='SV001'")
    load_students_to_pg(DSN, JSON)                              # nạp lại ghi đè về giá trị trong JSON
    assert pg.get("SV001")["gpa_semester"] == 3.35


def test_sql_injection_in_id_is_harmless(pg):
    assert pg.get("SV001' OR '1'='1") is None


def test_tool_with_pg_source_is_bound_to_session_user(settings, pipeline, pg):
    s = replace(settings, student_source="postgres", database_url=DSN)
    reg = build_registry(s, pipeline)
    ctx = lambda user: ToolContext(EvidenceStore(), s, date(2026, 12, 20), user)  # noqa: E731
    r = reg.execute(ToolCall("1", "get_student_record", {"student_id": "SV002", "fields": ["discipline"]}), ctx("SV001"))
    assert json.loads(r.content) == {"student_id": "SV001", "discipline": "không"}      # tham số lạ bị loại, vẫn là SV001
    assert not reg.execute(ToolCall("2", "get_student_record", {}), ctx("SV404")).ok      # không có hồ sơ
    assert not reg.execute(ToolCall("3", "get_student_record", {}), ctx(None)).ok         # chưa đăng nhập


def test_student_tool_reads_configured_source_json_vs_pg(settings, pipeline, pg):
    """M0-002: cùng tool interface, đổi STUDENT_SOURCE phải đổi đúng nguồn dữ liệu (JSON vs PostgreSQL)."""
    import psycopg

    # làm nguồn PG khác hẳn JSON để chứng minh tool đọc PG chứ không đọc file JSON
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("UPDATE students SET major = 'Khoa học máy tính', discipline = 'cảnh cáo' WHERE student_id='SV001'")

    json_settings = replace(settings, student_source="json")
    pg_settings = replace(settings, student_source="postgres", database_url=DSN)
    json_reg = build_registry(json_settings, pipeline)
    pg_reg = build_registry(pg_settings, pipeline)

    args = {"fields": ["major", "discipline"]}
    j = json.loads(json_reg.execute(ToolCall("j1", "get_student_record", args), ToolContext(EvidenceStore(), json_settings, date(2026, 12, 20), "SV001")).content)
    p = json.loads(pg_reg.execute(ToolCall("p1", "get_student_record", args), ToolContext(EvidenceStore(), pg_settings, date(2026, 12, 20), "SV001")).content)

    assert j["student_id"] == p["student_id"] == "SV001"
    assert j["major"] == "Công nghệ thông tin" and j["discipline"] == "không"
    assert p["major"] == "Khoa học máy tính" and p["discipline"] == "cảnh cáo"


def test_student_source_json_vs_postgres_same_student_different_gpa(settings, pipeline, pg, tmp_path):
    """M0 final review: same logical student A has different GPA in JSON vs PostgreSQL; source must control result."""
    import psycopg

    student_a = {
        "SV001": {
            "name": "Student A",
            "major": "CNTT",
            "gpa_semester": 3.0,
            "conduct_score": 80,
            "discipline": "không",
            "failed_courses": 0,
            "credits_registered": 15,
            "current_semester": "HK1",
            "leave_history": [],
        }
    }
    json_path = tmp_path / "students_a.json"
    json_path.write_text(json.dumps(student_a, ensure_ascii=False), encoding="utf-8")

    # Load different value into PostgreSQL for same student ID.
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("DELETE FROM leave_history; DELETE FROM students;")
        c.execute(
            "INSERT INTO students (student_id, name, major, gpa_semester, conduct_score, discipline, failed_courses, credits_registered, current_semester) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            ("SV001", "Student A", "CNTT", 3.8, 80, "không", 0, 15, "HK1"),
        )

    json_settings = replace(settings, student_source="json", students_path=str(json_path))
    pg_settings = replace(settings, student_source="postgres", database_url=DSN)
    json_reg = build_registry(json_settings, pipeline)
    pg_reg = build_registry(pg_settings, pipeline)
    ctx_j = ToolContext(EvidenceStore(), json_settings, date(2026, 12, 20), "SV001")
    ctx_p = ToolContext(EvidenceStore(), pg_settings, date(2026, 12, 20), "SV001")

    j = json.loads(json_reg.execute(ToolCall("j", "get_student_record", {"fields": ["gpa_semester"]}), ctx_j).content)
    p = json.loads(pg_reg.execute(ToolCall("p", "get_student_record", {"fields": ["gpa_semester"]}), ctx_p).content)

    assert j["gpa_semester"] == 3.0
    assert p["gpa_semester"] == 3.8


def test_postgres_unavailable_does_not_fallback_to_json(settings, pipeline, pg, tmp_path):
    """When STUDENT_SOURCE=postgres is configured but DB unavailable, fail clearly; never silently use JSON."""
    student_a = {
        "SV001": {
            "name": "Student A",
            "major": "CNTT",
            "gpa_semester": 3.0,
            "conduct_score": 80,
            "discipline": "không",
            "failed_courses": 0,
            "credits_registered": 15,
            "current_semester": "HK1",
            "leave_history": [],
        }
    }
    json_path = tmp_path / "students_a.json"
    json_path.write_text(json.dumps(student_a, ensure_ascii=False), encoding="utf-8")

    # Unreachable port -> real infrastructure unavailable (not trust-auth issue).
    bad_dsn = "postgresql://postgres:postgres@127.0.0.1:59999/agentic_rag"
    pg_settings = replace(settings, student_source="postgres", database_url=bad_dsn, students_path=str(json_path))
    reg = build_registry(pg_settings, pipeline)
    ctx = ToolContext(EvidenceStore(), pg_settings, date(2026, 12, 20), "SV001")

    with pytest.raises(Exception):
        reg.execute(ToolCall("p", "get_student_record", {"fields": ["gpa_semester"]}), ctx)

    # Sanity: JSON source still returns JSON data when explicitly configured.
    json_settings = replace(settings, student_source="json", students_path=str(json_path))
    json_reg = build_registry(json_settings, pipeline)
    j = json.loads(json_reg.execute(ToolCall("j", "get_student_record", {"fields": ["gpa_semester"]}), ToolContext(EvidenceStore(), json_settings, date(2026, 12, 20), "SV001")).content)
    assert j["gpa_semester"] == 3.0
