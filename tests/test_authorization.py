from datetime import date

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

import agentic_rag.app as api
from agentic_rag.agent.evidence import EvidenceStore
from agentic_rag.auth import Principal
from agentic_rag.authorization import (
    AuthorizationConfigurationError,
    Permission,
    Role,
    parse_role_bindings,
    principal_with_roles,
    require_permissions,
)
from agentic_rag.llm.base import ToolCall
from agentic_rag.tools import ToolContext, build_registry


def test_no_role_gets_no_default_permissions_and_authn_is_distinct_from_authz(
    auth_env, monkeypatch, bearer_headers
):
    monkeypatch.setenv("RBAC_ROLE_BINDINGS", "{}")
    client = TestClient(api.app)
    assert client.get("/pending").status_code == 401
    assert client.get("/pending", headers=bearer_headers("SV001")).status_code == 403


def test_assigned_student_role_allows_only_declared_self_endpoint(auth_env, bearer_headers):
    client = TestClient(api.app)
    assert client.get("/pending", headers=bearer_headers("SV001")).status_code == 200


def test_staff_role_lacks_student_pending_permission(auth_env, monkeypatch, bearer_headers):
    monkeypatch.setenv("RBAC_ROLE_BINDINGS", '{"EMP001":["staff"]}')
    response = TestClient(api.app).get("/pending", headers=bearer_headers("EMP001"))
    assert response.status_code == 403


def test_multiple_roles_union_permissions(auth_env):
    bindings = parse_role_bindings('{"SV001":["staff","student"]}')
    principal = principal_with_roles(Principal("SV001", "issuer", "jwt"), bindings)
    assert set(principal.roles) == {Role.STAFF, Role.STUDENT}
    assert Permission.PENDING_READ_SELF in principal.permissions
    assert Permission.DOCUMENTS_SEARCH in principal.permissions


def test_role_assignment_fails_closed_for_unknown_role():
    with pytest.raises(AuthorizationConfigurationError):
        parse_role_bindings('{"SV001":["superuser"]}')


def test_admin_endpoint_requires_server_assigned_admin_role(auth_env, monkeypatch, bearer_headers):
    test_api = FastAPI()

    @test_api.post("/admin/probe")
    def admin_probe(
        _body: dict,
        principal: Principal = Depends(require_permissions(
            Permission.ADMIN_CONSOLE, principal_dependency=api.current_principal
        )),
    ):
        return {"roles": [role.value for role in principal.roles]}

    client = TestClient(test_api)
    monkeypatch.setenv("RBAC_ROLE_BINDINGS", '{"SV001":["student"],"ADMIN1":["admin"]}')
    forged = client.post(
        "/admin/probe",
        json={"role": "admin", "permissions": ["admin:console"]},
        headers={**bearer_headers("SV001", roles=["admin"]), "X-Role": "admin", "X-Permissions": "admin:console"},
    )
    assert forged.status_code == 403
    allowed = client.post("/admin/probe", json={}, headers=bearer_headers("ADMIN1"))
    assert allowed.status_code == 200 and allowed.json()["roles"] == ["admin"]


def test_tool_registry_denies_agent_call_without_required_principal_permission(settings, pipeline):
    registry = build_registry(settings, pipeline)
    principal = Principal(
        "SV001", "issuer", "jwt", roles=("student",),
        permissions=frozenset({Permission.CHAT_USE}),
    )
    context = ToolContext(
        EvidenceStore(), settings, date(2026, 12, 20), "SV001", principal=principal
    )
    denied = registry.execute(ToolCall("t1", "get_student_record", {}), context)
    assert not denied.ok and "quyền" in denied.content.lower()


def test_tool_registry_executes_when_principal_has_permission(settings, pipeline):
    registry = build_registry(settings, pipeline)
    principal = Principal(
        "SV001", "issuer", "jwt", roles=("student",),
        permissions=frozenset({Permission.STUDENT_RECORD_READ_SELF}),
    )
    context = ToolContext(
        EvidenceStore(), settings, date(2026, 12, 20), "SV001", principal=principal
    )
    result = registry.execute(ToolCall("t1", "get_student_record", {}), context)
    assert result.ok and '"student_id": "SV001"' in result.content
