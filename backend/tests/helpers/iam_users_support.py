"""用户、部门、选人接口测试的公共部分：路由、地址、造数据与读审计的小工具。

async with build_iam_app(*ROUTERS, settings=test_settings) as h:
    admin = await h.login_as("admin", permissions=USER_ADMIN)
    team = await new_group(h.store, "平台")
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.core.audit import AuditLogTable
from app.iam.api.directory import router as directory_router
from app.iam.api.groups import router as groups_router
from app.iam.api.users import router as users_router
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import (
    BindingRecord,
    GrantRecord,
    GroupRecord,
    IamStore,
    NewGroup,
    NewRole,
    RoleRecord,
)
from tests.helpers.audit_memory import MemoryAuditSink

ROUTERS = (users_router, groups_router, directory_router)

BASE_URL = "/api/admin/v1/iam"
USERS_URL = f"{BASE_URL}/users"
GROUPS_URL = f"{BASE_URL}/groups"
DIRECTORY_URL = f"{BASE_URL}/directory/search"

KB = ResourceType.KNOWLEDGE_BASE
AGENT = ResourceType.AGENT

# 用户与会话管理的全部权限码（不含部门、角色）
USER_ADMIN = frozenset(
    {
        "iam.user.read",
        "iam.user.create",
        "iam.user.update",
        "iam.user.disable",
        "iam.user.reset_password",
        "iam.user.delete",
        "iam.session.read",
        "iam.session.revoke",
    }
)
GROUP_ADMIN = frozenset({"iam.group.read", "iam.group.manage"})


def user_url(user_id: str, *parts: str) -> str:
    return "/".join([USERS_URL, user_id, *parts])


def group_url(group_id: str, *parts: str) -> str:
    return "/".join([GROUPS_URL, group_id, *parts])


def user_subject(user_id: str) -> Subject:
    return Subject(SubjectType.USER, user_id)


def group_subject(group_id: str) -> Subject:
    return Subject(SubjectType.GROUP, group_id)


async def new_group(
    store: IamStore, name: str, parent_id: str | None = None, *, sort_order: int = 0
) -> GroupRecord:
    return await store.create_group(NewGroup(name=name, parent_id=parent_id, sort_order=sort_order))


async def new_role(store: IamStore, name: str, *codes: str) -> RoleRecord:
    return await store.create_role(NewRole(name=name, description="", permissions=frozenset(codes)))


async def bind(store: IamStore, role_id: str, subject: Subject) -> None:
    await store.add_role_binding(BindingRecord(role_id, subject, None, datetime.now(UTC)))


async def grant(
    store: IamStore,
    resource_type: ResourceType,
    resource_id: str,
    subject: Subject,
    level: Level = Level.VIEW,
) -> GrantRecord:
    record = GrantRecord(
        resource_type=resource_type,
        resource_id=resource_id,
        subject=subject,
        level=level,
        granted_by=None,
        granted_at=datetime.now(UTC),
    )
    return await store.upsert_resource_grant(record)


async def grant_keys(
    store: IamStore, resource_type: ResourceType, resource_id: str
) -> set[tuple[str, str, int]]:
    """某个资源上的授权行：（主体类型, 主体 id, 级别）。"""
    grants = await store.list_resource_grants(resource_type, resource_id)
    return {(g.subject.type.value, g.subject.id, int(g.level)) for g in grants}


def rows_of(audit: MemoryAuditSink, action: str) -> list[AuditLogTable]:
    """同事务记下的成功审计（record），按动作名筛。"""
    return [row for row in audit.rows if row.action == action]


def denials(audit: MemoryAuditSink) -> list[AuditLogTable]:
    """独立事务记下的拒绝审计（record_denied）。"""
    return [row for row in audit.detached_rows if row.action == "authz.denied"]
