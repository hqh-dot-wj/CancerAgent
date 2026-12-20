"""选人接口 GET /directory/search（设计 5.2）：启用中的用户和部门，可按 type 只搜一类，不含全员。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.iam.ports import UserStatus
from tests.helpers.iam_app import IamTestApp, LoggedIn, build_iam_app
from tests.helpers.iam_users_support import DIRECTORY_URL, ROUTERS, USERS_URL, new_group

pytestmark = pytest.mark.unit

DIRECTORY = frozenset({"iam.directory.read"})


@pytest.fixture
async def h(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    async with build_iam_app(*ROUTERS, settings=test_settings) as harness:
        yield harness


@pytest.fixture
async def actor(h: IamTestApp) -> LoggedIn:
    return await h.login_as("actor", permissions=DIRECTORY)


async def search(actor: LoggedIn, **params: Any) -> list[dict[str, Any]]:
    resp = await actor.client.get(DIRECTORY_URL, params=params)
    assert resp.status_code == HTTPStatus.OK, resp.text
    result: list[dict[str, Any]] = resp.json()
    return result


async def test_returns_active_users_and_groups_with_details(h: IamTestApp, actor: LoggedIn) -> None:
    root = await new_group(h.store, "总部")
    child = await new_group(h.store, "平台组", root.id)
    alice = await h.create_user("plat.alice", display_name="Alice")
    off = await h.create_user("plat.off")
    gone = await h.create_user("plat.gone")
    await h.store.update_user(off.id, {"status": UserStatus.DISABLED})
    await h.store.soft_delete_user(gone.id, datetime.now(UTC))
    top = await new_group(h.store, "平台中心")

    # 部门按排序值、名称排；顶层部门没有上级路径
    result = await search(actor, q="平台")
    assert result == [
        {"subject_type": "group", "subject_id": top.id, "name": "平台中心", "detail": None},
        {"subject_type": "group", "subject_id": child.id, "name": "平台组", "detail": "总部"},
    ]
    result = await search(actor, q="plat")
    assert result == [
        {"subject_type": "user", "subject_id": alice.id, "name": "Alice", "detail": "plat.alice"}
    ]


async def test_group_detail_is_full_parent_path(h: IamTestApp, actor: LoggedIn) -> None:
    root = await new_group(h.store, "总部")
    mid = await new_group(h.store, "研发", root.id)
    leaf = await new_group(h.store, "平台组", mid.id)
    [out] = await search(actor, q="平台组")
    assert (out["subject_id"], out["detail"]) == (leaf.id, "总部 / 研发")


async def test_never_returns_everyone(h: IamTestApp, actor: LoggedIn) -> None:
    for q in ("全员", "everyone", "*"):
        result = await search(actor, q=q)
        assert all(item["subject_type"] != "everyone" for item in result)


async def test_users_are_matched_by_name_but_not_by_email(h: IamTestApp, actor: LoggedIn) -> None:
    """选人结果不含邮箱，所以也不按邮箱匹配：否则只有选人权限的人能逐字符试出别人的邮箱。"""
    bob = await h.create_user("bob.w", display_name="鲍勃")
    await h.store.update_user(bob.id, {"email": "secret.mailbox@corp.cn"})
    for q in ("secret", "s", "mailbox@", "corp.cn", "secret.mailbox@corp.cn"):
        assert await search(actor, q=q, type="user") == [], q
    for q in ("bob", "B.W", "鲍"):
        [found] = await search(actor, q=q, type="user")
        assert found == {
            "subject_type": "user",
            "subject_id": bob.id,
            "name": "鲍勃",
            "detail": "bob.w",
        }

    # 有 iam.user.read 的人在用户列表里照样能按邮箱找（列表本来就返回邮箱）
    admin = await h.login_as("admin", permissions={"iam.user.read"})
    body = (await admin.client.get(USERS_URL, params={"q": "secret.mailbox"})).json()
    assert [(item["id"], item["email"]) for item in body["items"]] == [
        (bob.id, "secret.mailbox@corp.cn")
    ]


async def test_type_user_fills_limit_with_users_even_when_groups_match(
    h: IamTestApp, actor: LoggedIn
) -> None:
    for i in range(5):
        await new_group(h.store, f"sales-{i}")
    users = [await h.create_user(f"sales.u{i}") for i in range(4)]

    result = await search(actor, q="sales", type="user", limit=3)
    assert len(result) == 3
    assert {item["subject_type"] for item in result} == {"user"}
    assert {item["subject_id"] for item in result} <= {user.id for user in users}


async def test_type_group_returns_only_groups(h: IamTestApp, actor: LoggedIn) -> None:
    groups = [await new_group(h.store, f"sales-{i}") for i in range(3)]
    for i in range(5):
        await h.create_user(f"sales.u{i}")
    result = await search(actor, q="sales", type="group", limit=3)
    assert {item["subject_type"] for item in result} == {"group"}
    assert {item["subject_id"] for item in result} == {group.id for group in groups}


async def test_mixed_search_shares_limit_between_users_and_groups(
    h: IamTestApp, actor: LoggedIn
) -> None:
    for i in range(5):
        await new_group(h.store, f"sales-{i}")
    for i in range(5):
        await h.create_user(f"sales.u{i}")

    result = await search(actor, q="sales", limit=4)
    kinds = [item["subject_type"] for item in result]
    assert kinds == ["user", "user", "group", "group"]
    # 一类不够时名额让给另一类
    result = await search(actor, q="sales.u", limit=4)
    assert [item["subject_type"] for item in result] == ["user"] * 4
    result = await search(actor, q="sales-", limit=4)
    assert [item["subject_type"] for item in result] == ["group"] * 4


async def test_default_limit_is_twenty(h: IamTestApp, actor: LoggedIn) -> None:
    for i in range(25):
        await h.create_user(f"bulk.u{i:02d}")
    assert len(await search(actor, q="bulk", type="user")) == 20


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"q": ""},
        {"q": "x" * 65},
        {"q": "a", "type": "everyone"},
        {"q": "a", "type": "role"},
        {"q": "a", "limit": 0},
        {"q": "a", "limit": 51},
    ],
)
async def test_rejects_bad_params(actor: LoggedIn, params: dict[str, Any]) -> None:
    resp = await actor.client.get(DIRECTORY_URL, params=params)
    assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


async def test_requires_directory_permission(h: IamTestApp) -> None:
    other = await h.login_as("other", permissions={"iam.user.read"})
    resp = await other.client.get(DIRECTORY_URL, params={"q": "a"})
    assert resp.status_code == HTTPStatus.FORBIDDEN
    resp = await h.client().get(DIRECTORY_URL, params={"q": "a"})
    assert resp.status_code == HTTPStatus.UNAUTHORIZED
