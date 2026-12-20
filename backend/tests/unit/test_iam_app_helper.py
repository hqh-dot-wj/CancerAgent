"""公共测试装配 tests/helpers/iam_app.py 自身的测试。

会话 Cookie、CSRF、守卫、资源解析都按生产路径走。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

import pytest
from fastapi import APIRouter, Depends

from app.core.config import Settings
from app.iam.deps import DbSessionDep, PendingPrincipalDep, PrincipalDep, require_permission
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord
from app.iam.principal import Principal
from app.iam.resource_deps import AuthorizedResource, require_resource
from app.iam.resources import ResourceRef
from tests.helpers.iam_app import build_iam_app

pytestmark = pytest.mark.unit

router = APIRouter(prefix="/api/test")


@router.get("/me")
async def who_am_i(principal: PrincipalDep) -> dict[str, object]:
    return {"user_id": principal.user_id, "permissions": sorted(principal.permissions)}


@router.get("/pending")
async def pending(principal: PendingPrincipalDep) -> dict[str, str]:
    return {"user_id": principal.user_id}


@router.post("/write")
async def write(
    principal: Annotated[Principal, Depends(require_permission("iam.user.update"))],
) -> None:
    return None


@router.get("/kbs/{kb_id}")
async def read_kb(
    kb_id: str,
    auth: Annotated[
        AuthorizedResource, Depends(require_resource(ResourceType.KNOWLEDGE_BASE, "kb_id", "view"))
    ],
) -> dict[str, object]:
    return {"id": kb_id, "actions": sorted(auth.actions)}


@router.get("/db")
async def touch_db(session: DbSessionDep) -> None:
    await session.commit()


async def test_login_as_uses_real_session_cookie(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        alice = await h.login_as("alice", permissions={"iam.user.read"})
        resp = await alice.client.get("/api/test/me")
        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == {"user_id": alice.user.id, "permissions": ["iam.user.read"]}
        assert (await h.client().get("/api/test/me")).status_code == HTTPStatus.UNAUTHORIZED


async def test_must_change_password_only_reaches_pending_routes(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        bob = await h.login_as("bob", must_change_password=True)
        resp = await bob.client.get("/api/test/me")
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert resp.json()["code"] == "PASSWORD_CHANGE_REQUIRED"
        assert (await bob.client.get("/api/test/pending")).status_code == HTTPStatus.OK


async def test_csrf_header_required_for_writes(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("carol", permissions={"iam.user.update"})
        logged = await h.login(user)
        assert (await logged.client.post("/api/test/write")).status_code == HTTPStatus.OK
        bare = h.client(csrf_header=False, token=logged.token)
        resp = await bare.post("/api/test/write")
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert resp.json()["code"] == "CSRF_REJECTED"


async def test_permission_denial_is_audited(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        dave = await h.login_as("dave")
        resp = await dave.client.post("/api/test/write")
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert resp.json()["code"] == "PERMISSION_DENIED"
        assert h.audit.actions() == ["authz.denied"]


async def test_super_admin_has_everything(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        root = await h.login_as("root", super_admin=True)
        assert (await root.client.post("/api/test/write")).status_code == HTTPStatus.OK


async def test_fake_resolver_feeds_resource_guard(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        eve = await h.login_as("eve")
        h.resolver(ResourceType.KNOWLEDGE_BASE).add(
            ResourceRef(ResourceType.KNOWLEDGE_BASE, "kb_1", owner_id="someone", name="手册")
        )
        assert (await eve.client.get("/api/test/kbs/kb_1")).status_code == HTTPStatus.NOT_FOUND
        await h.store.upsert_resource_grant(
            GrantRecord(
                resource_type=ResourceType.KNOWLEDGE_BASE,
                resource_id="kb_1",
                subject=Subject(SubjectType.USER, eve.user.id),
                level=Level.VIEW,
                granted_by=None,
                granted_at=eve.user.created_at,
            )
        )
        resp = await eve.client.get("/api/test/kbs/kb_1")
        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == {"id": "kb_1", "actions": ["view"]}


async def test_database_session_is_not_available_in_unit_tests(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        with pytest.raises(AssertionError, match="单测不连数据库"):
            await h.client().get("/api/test/db")
