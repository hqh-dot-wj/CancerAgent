"""资源授权路由测试的共用小工具：接口地址、预置资源与授权行、取审计行。

配合 tests/helpers/iam_app.py 使用：

    async with build_iam_app(grants_router, settings=test_settings) as h:
        owner = await h.login_as("owner")
        add_kb(h, owner.user.id)
        await seed_grant(h, user_subject(peer.id), Level.EDIT)
        resp = await owner.client.get(grants_url())
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx

from app.core.audit import AuditLogTable
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord
from app.iam.resources import ResourceRef
from tests.helpers.iam_app import IamTestApp

KB = ResourceType.KNOWLEDGE_BASE
TOOL = ResourceType.TOOL
KB_ID = "kb_1"
KB_NAME = "手册"
TOOL_ID = "tool_1"
RESOURCES_URL = "/api/admin/v1/iam/resources"
SEEDED_AT = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


def grants_url(rid: str = KB_ID, rtype: str = KB) -> str:
    return f"{RESOURCES_URL}/{rtype}/{rid}/grants"


def grant_row_url(subject: Subject, rid: str = KB_ID, rtype: str = KB) -> str:
    return f"{grants_url(rid, rtype)}/{SubjectType(subject.type).value}/{subject.id}"


def transfer_url(rid: str = KB_ID, rtype: str = KB) -> str:
    return f"{RESOURCES_URL}/{rtype}/{rid}/transfer"


def user_subject(user_id: str) -> Subject:
    return Subject(SubjectType.USER, user_id)


def group_subject(group_id: str) -> Subject:
    return Subject(SubjectType.GROUP, group_id)


def grant_body(subject: Subject, level: int) -> dict[str, object]:
    return {
        "subject_type": SubjectType(subject.type).value,
        "subject_id": subject.id,
        "level": level,
    }


def add_kb(h: IamTestApp, owner_id: str, rid: str = KB_ID, name: str = KB_NAME) -> ResourceRef:
    return h.resolver(KB).add(ResourceRef(KB, rid, owner_id=owner_id, name=name))


def add_tool(h: IamTestApp, rid: str = TOOL_ID, name: str = "搜索") -> ResourceRef:
    return h.resolver(TOOL).add(ResourceRef(TOOL, rid, owner_id=None, name=name))


async def seed_grant(
    h: IamTestApp,
    subject: Subject,
    level: Level,
    *,
    rid: str = KB_ID,
    rtype: ResourceType = KB,
    granted_by: str | None = None,
    minutes: int = 0,
) -> GrantRecord:
    """直接写一行授权；minutes 让授权时间错开（存储按授权时间返回，列表要按主体重新排序）。"""
    granted_at = SEEDED_AT + timedelta(minutes=minutes)
    return await h.store.upsert_resource_grant(
        GrantRecord(rtype, rid, subject, level, granted_by=granted_by, granted_at=granted_at)
    )


async def stored_level(h: IamTestApp, subject: Subject, rid: str = KB_ID) -> Level | None:
    grant = await h.store.get_resource_grant(KB, rid, subject)
    return grant.level if grant is not None else None


def problem(resp: httpx.Response) -> tuple[int, str, str]:
    """problem 响应里与请求路径无关的部分，用来比较两次拒绝是否一模一样。"""
    body = resp.json()
    return body["status"], body["code"], body["title"]


def status_and_code(resp: httpx.Response) -> tuple[int, str]:
    return resp.status_code, resp.json()["code"]


def resource_columns(row: AuditLogTable) -> tuple[str | None, str | None, str | None]:
    return row.resource_type, row.resource_id, row.resource_name


def audit_rows(h: IamTestApp, action: str) -> list[AuditLogTable]:
    """同事务写入的审计（成功操作）。"""
    return [row for row in h.audit.rows if row.action == action]


def denial_rows(h: IamTestApp) -> list[AuditLogTable]:
    """独立事务写入的拒绝审计。"""
    return [row for row in h.audit.detached_rows if row.action == "authz.denied"]
