"""K2b 守卫测试（不连数据库）：真实的知识库、文档、术语子路由 + IAM 内存装配。

过了守卫的请求会碰到占位的数据库会话并当场报错，所以这里只测拒绝：401、404、403。
放行之后的行为由 tests/integration 下的 PG 路由测试覆盖。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus

from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts

from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.iam.deps import guard_label
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord, UserRecord
from app.iam.resources import ResourceRef
from app.knowledge.router import KNOWLEDGE_API_PREFIX
from tests.helpers.iam_app import IamTestApp, LoggedIn, attach_iam_test_state
from tests.helpers.knowledge_bases_support import k2b_router

KB = ResourceType.KNOWLEDGE_BASE
KB_ID = str(uuid.uuid4())
DOCUMENT_ID = str(uuid.uuid4())
TERM_ID = str(uuid.uuid4())
UNKNOWN_KB_ID = str(uuid.uuid4())


@dataclass(frozen=True)
class RouteCase:
    """一个接口：方法、相对知识库前缀的路径模板、守卫要求的动作。"""

    method: str
    template: str
    action: str

    def url(self, kb_id: str = KB_ID) -> str:
        path = self.template.format(kb_id=kb_id, document_id=DOCUMENT_ID, term_id=TERM_ID)
        return KNOWLEDGE_API_PREFIX + path


@dataclass(frozen=True)
class Actors:
    owner: LoggedIn
    stranger: LoggedIn
    viewer: LoggedIn
    editor: LoggedIn
    manager: LoggedIn  # 只有 knowledge.manage_any：能管不能看


def build_guard_app(settings: Settings) -> IamTestApp:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(k2b_router())
    return attach_iam_test_state(app, settings=settings)


async def _grant(harness: IamTestApp, user: UserRecord, level: Level) -> None:
    await harness.store.upsert_resource_grant(
        GrantRecord(
            resource_type=KB,
            resource_id=KB_ID,
            subject=Subject(SubjectType.USER, user.id),
            level=level,
            granted_by=None,
            granted_at=datetime.now(UTC),
        )
    )


async def seed_actors(harness: IamTestApp) -> Actors:
    owner = await harness.login_as("owner")
    harness.resolver(KB).add(ResourceRef(KB, KB_ID, owner_id=owner.user.id, name="产品手册"))
    viewer = await harness.login_as("viewer")
    editor = await harness.login_as("editor")
    await _grant(harness, viewer.user, Level.VIEW)
    await _grant(harness, editor.user, Level.EDIT)
    return Actors(
        owner=owner,
        stranger=await harness.login_as("stranger"),
        viewer=viewer,
        editor=editor,
        manager=await harness.login_as("manager", permissions={"knowledge.manage_any"}),
    )


def route_guards(harness: IamTestApp) -> dict[tuple[str, str], set[str]]:
    """应用里每个接口（方法, 相对前缀的路径）依赖树上的守卫标签。"""
    found: dict[tuple[str, str], set[str]] = {}
    for ctx in iter_route_contexts(harness.app.routes):
        if not isinstance(ctx.original_route, APIRoute):
            continue
        labels: set[str] = set()
        pending = [ctx.dependant]
        while pending:
            current = pending.pop()
            label = guard_label(current.call) if current.call is not None else None
            if label is not None:
                labels.add(label)
            pending.extend(current.dependencies)
        path = (ctx.path or "").removeprefix(KNOWLEDGE_API_PREFIX)
        for method in ctx.methods:
            found[(method, path)] = labels
    return found


async def assert_rejected(
    who: LoggedIn, case: RouteCase, status: HTTPStatus, code: str, *, kb_id: str = KB_ID
) -> None:
    """不带请求体：守卫在解析请求体之前执行，拒绝的结果和请求体无关。"""
    response = await who.client.request(case.method, case.url(kb_id))
    assert response.status_code == status, (case, response.text)
    assert response.json()["code"] == code, case
