"""角色接口测试的公共部分：接口地址、九个接口的清单、拒绝审计的取法与两个存储替身。

- RecordingStore：记下角色绑定写方法的调用顺序，断言整体替换走的是批量方法；
- ConcurrentRevokeStore：在取超级管理员锁的那一刻，模拟另一个事务刚撤掉了某人的超级管理员角色。
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.audit import AuditLogTable
from app.iam.permissions import DEFAULT_ROLES, SUPER_ADMIN_ROLE_ID, Subject, SubjectType
from app.iam.ports import BindingRecord
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.iam_memory_store import InMemoryIamStore

BASE = "/api/admin/v1/iam"
PERMISSIONS_URL = f"{BASE}/permissions"
ROLES_URL = f"{BASE}/roles"

READ = "iam.role.read"
MANAGE = "iam.role.manage"
ASSIGN = "iam.role.assign"

SEED_PERMISSIONS = {seed.id: seed.permissions for seed in DEFAULT_ROLES}
ADMIN_CODES = SEED_PERMISSIONS["role_admin"]
BUILDER_CODES = SEED_PERMISSIONS["role_builder"]
AUDITOR_CODES = SEED_PERMISSIONS["role_auditor"]

T0 = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)


def role_url(role_id: str) -> str:
    return f"{ROLES_URL}/{role_id}"


def bindings_url(role_id: str) -> str:
    return f"{role_url(role_id)}/bindings"


def binding_url(role_id: str, subject: Subject) -> str:
    return f"{bindings_url(role_id)}/{SubjectType(subject.type).value}/{subject.id}"


def user_roles_url(user_id: str) -> str:
    return f"{BASE}/users/{user_id}/roles"


def user_of(user_id: str) -> Subject:
    return Subject(SubjectType.USER, user_id)


def group_of(group_id: str) -> Subject:
    return Subject(SubjectType.GROUP, group_id)


def binding(
    role_id: str, subject: Subject, *, granted_by: str | None = None, at: datetime = T0
) -> BindingRecord:
    return BindingRecord(role_id=role_id, subject=subject, granted_by=granted_by, granted_at=at)


def subject_body(subject: Subject) -> dict[str, str]:
    """POST /roles/{role_id}/bindings 的请求体。"""
    return {"subject_type": SubjectType(subject.type).value, "subject_id": subject.id}


def denials(audit: MemoryAuditSink) -> list[AuditLogTable]:
    return [row for row in audit.detached_rows if row.action == "authz.denied"]


@dataclass(frozen=True)
class Endpoint:
    """一个接口：路由模板（相对 BASE）、实际请求地址、所需权限码、合法的请求体。"""

    method: str
    template: str
    url: str
    permission: str
    body: dict[str, Any] | None = None

    def __str__(self) -> str:
        return f"{self.method} {self.template}"


_TARGET = user_of("usr_target")

ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("GET", "/permissions", PERMISSIONS_URL, READ),
    Endpoint("GET", "/roles", ROLES_URL, READ),
    Endpoint("POST", "/roles", ROLES_URL, MANAGE, {"name": "运营", "permissions": []}),
    Endpoint(
        "PATCH", "/roles/{role_id}", role_url("role_builder"), MANAGE, {"description": "说明"}
    ),
    Endpoint("DELETE", "/roles/{role_id}", role_url("role_builder"), MANAGE),
    Endpoint("GET", "/roles/{role_id}/bindings", bindings_url("role_builder"), READ),
    Endpoint(
        "POST",
        "/roles/{role_id}/bindings",
        bindings_url("role_builder"),
        ASSIGN,
        subject_body(_TARGET),
    ),
    Endpoint(
        "DELETE",
        "/roles/{role_id}/bindings/{subject_type}/{subject_id}",
        binding_url("role_builder", _TARGET),
        ASSIGN,
    ),
    Endpoint(
        "PUT",
        "/users/{user_id}/roles",
        user_roles_url(_TARGET.id),
        ASSIGN,
        {"role_ids": ["role_builder"]},
    ),
)


class RecordingStore(InMemoryIamStore):
    """binding_writes 按顺序记下角色绑定的写方法名（单条方法内部会再调批量方法，两个都记）。"""

    def __init__(self) -> None:
        super().__init__()
        self.binding_writes: list[str] = []

    async def add_role_binding(self, binding: BindingRecord) -> bool:
        self.binding_writes.append("add_role_binding")
        return await super().add_role_binding(binding)

    async def add_role_bindings(self, bindings: Collection[BindingRecord]) -> int:
        self.binding_writes.append("add_role_bindings")
        return await super().add_role_bindings(bindings)

    async def remove_role_binding(self, role_id: str, subject: Subject) -> bool:
        self.binding_writes.append("remove_role_binding")
        return await super().remove_role_binding(role_id, subject)

    async def remove_role_bindings(self, subject: Subject, role_ids: Collection[str]) -> int:
        self.binding_writes.append("remove_role_bindings")
        return await super().remove_role_bindings(subject, role_ids)


class ConcurrentRevokeStore(InMemoryIamStore):
    """revoke_on_lock 给出用户 id 时，下一次取超级管理员锁之前先撤掉他的超级管理员角色。

    相当于两个超级管理员同时撤销对方、对方的事务先提交：本请求拿到锁之后再计数，已经只剩一个。
    """

    def __init__(self) -> None:
        super().__init__()
        self.revoke_on_lock: str | None = None

    async def lock_super_admins(self) -> None:
        user_id, self.revoke_on_lock = self.revoke_on_lock, None
        if user_id is not None:
            await self.remove_role_binding(SUPER_ADMIN_ROLE_ID, user_of(user_id))
