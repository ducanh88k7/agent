"""Server-side role assignments and reusable permission checks."""
from __future__ import annotations

import json
import os
from dataclasses import replace
from enum import Enum
from typing import Callable, Mapping

from fastapi import Depends, HTTPException

from .auth import Principal


class Role(str, Enum):
    STUDENT = "student"
    STAFF = "staff"
    ADMIN = "admin"


class Permission(str, Enum):
    CHAT_USE = "chat:use"
    DOCUMENTS_SEARCH = "documents:search"
    CALCULATE = "utility:calculate"
    DATE_MATH = "utility:date_math"
    STUDENT_RECORD_READ_SELF = "student:record:read:self"
    LEAVE_REQUEST_CREATE_SELF = "student:leave:create:self"
    PENDING_READ_SELF = "pending:read:self"
    PENDING_CONFIRM_SELF = "pending:confirm:self"
    ADMIN_CONSOLE = "admin:console"


_COMMON_PERMISSIONS = frozenset({
    Permission.CHAT_USE,
    Permission.DOCUMENTS_SEARCH,
    Permission.CALCULATE,
    Permission.DATE_MATH,
})
_ROLE_PERMISSIONS = {
    Role.STUDENT: _COMMON_PERMISSIONS | frozenset({
        Permission.STUDENT_RECORD_READ_SELF,
        Permission.LEAVE_REQUEST_CREATE_SELF,
        Permission.PENDING_READ_SELF,
        Permission.PENDING_CONFIRM_SELF,
    }),
    Role.STAFF: _COMMON_PERMISSIONS,
    Role.ADMIN: frozenset(Permission),
}


class AuthorizationConfigurationError(ValueError):
    """Role binding configuration is invalid; messages contain no credentials."""


def parse_role_bindings(raw: str | None) -> dict[str, tuple[Role, ...]]:
    """Parse explicit subject -> roles assignments; an absent value grants nothing."""
    if raw is None or not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        raise AuthorizationConfigurationError("RBAC_ROLE_BINDINGS must contain a JSON object.") from None
    if not isinstance(value, dict):
        raise AuthorizationConfigurationError("RBAC_ROLE_BINDINGS must contain a JSON object.")

    bindings: dict[str, tuple[Role, ...]] = {}
    for subject, role_values in value.items():
        if not isinstance(subject, str) or not subject.strip() or not isinstance(role_values, list):
            raise AuthorizationConfigurationError("Each role binding must map a subject to a list of roles.")
        roles: list[Role] = []
        for role_value in role_values:
            if not isinstance(role_value, str):
                raise AuthorizationConfigurationError("Role names must be strings.")
            try:
                role = Role(role_value)
            except ValueError:
                raise AuthorizationConfigurationError("RBAC_ROLE_BINDINGS contains an unknown role.") from None
            if role not in roles:
                roles.append(role)
        bindings[subject] = tuple(roles)
    return bindings


def role_bindings_from_env() -> dict[str, tuple[Role, ...]]:
    return parse_role_bindings(os.getenv("RBAC_ROLE_BINDINGS"))


def principal_with_roles(
    principal: Principal, bindings: Mapping[str, tuple[Role, ...]]
) -> Principal:
    roles = bindings.get(principal.user_id, ())
    permissions = frozenset(
        permission for role in roles for permission in _ROLE_PERMISSIONS[role]
    )
    return replace(principal, roles=roles, permissions=permissions)


def require_permissions(
    *required: Permission,
    principal_dependency: Callable,
):
    """Create a dependency that fails closed when a Principal lacks any permission."""
    if not required:
        raise ValueError("At least one permission is required.")

    def dependency(principal: Principal = Depends(principal_dependency)) -> Principal:
        if any(permission not in principal.permissions for permission in required):
            raise HTTPException(403, "Không đủ quyền để thực hiện thao tác này.")
        return principal

    return dependency
