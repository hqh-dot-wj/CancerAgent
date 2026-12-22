"""按 id 批量查姓名 GET /directory/users（knowledge-admin-v2.md 第 2.5 节）。

只要求登录（不要 iam.directory.read），结果只有 id、姓名、用户名、状态，不含邮箱；
停用的照样返回，查不到和已删除的不返回；1–100 个 id，超出 422。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from http import HTTPStatus

import pytest

from app.core.config import Settings
from app.iam.ports import UserStatus
from app.iam.schemas.directory import DIRECTORY_RESOLVE_MAX
from tests.helpers.iam_app import IamTestApp, build_iam_app
from tests.helpers.iam_users_support import BASE_URL, ROUTERS

pytestmark = pytest.mark.security

USERS_URL = f"{BASE_URL}/directory/users"


@pytest.fixture
async def h(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    async with build_iam_app(*ROUTERS, settings=test_settings) as harness:
        yield harness


async def test_requires_login_only(h: IamTestApp) -> None:
    alice = await h.create_user("alice")
    anonymous = await h.client().get(USERS_URL, params={"ids": [alice.id]})
    assert anonymous.status_code == HTTPStatus.UNAUTHORIZED
    nobody = await h.login_as("nobody")  # 没有任何权限码
    resp = await nobody.client.get(USERS_URL, params={"ids": [alice.id]})
    assert resp.status_code == HTTPStatus.OK, resp.text
    assert [item["id"] for item in resp.json()] == [alice.id]


async def test_returns_names_without_email_keeps_disabled_drops_deleted(h: IamTestApp) -> None:
    viewer = await h.login_as("viewer")
    alice = await h.create_user("alice", display_name="艾丽丝")
    off = await h.create_user("off", display_name="停用的人")
    gone = await h.create_user("gone")
    await h.store.update_user(alice.id, {"email": "alice@example.com"})
    await h.store.update_user(off.id, {"status": UserStatus.DISABLED})
    await h.store.soft_delete_user(gone.id, datetime.now(UTC))
    ids = [off.id, "usr_missing", alice.id, off.id, gone.id]
    resp = await viewer.client.get(USERS_URL, params={"ids": ids})
    assert resp.status_code == HTTPStatus.OK, resp.text
    assert resp.json() == [
        {"id": off.id, "display_name": "停用的人", "username": "off", "status": "disabled"},
        {"id": alice.id, "display_name": "艾丽丝", "username": "alice", "status": "active"},
    ]
    assert "alice@example.com" not in resp.text


async def test_rejects_empty_and_too_many_ids(h: IamTestApp) -> None:
    viewer = await h.login_as("viewer")
    empty = await viewer.client.get(USERS_URL)
    assert empty.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    many = [f"usr_{n}" for n in range(DIRECTORY_RESOLVE_MAX + 1)]
    too_many = await viewer.client.get(USERS_URL, params={"ids": many})
    assert too_many.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    at_limit = await viewer.client.get(USERS_URL, params={"ids": many[:DIRECTORY_RESOLVE_MAX]})
    assert at_limit.status_code == HTTPStatus.OK
    assert at_limit.json() == []
