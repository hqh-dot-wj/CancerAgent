"""删除用户与转移名下资源（设计 2.6）：顺序、原子性（检查都在第一次写入之前）、清理范围。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from http import HTTPStatus

import pytest

from app.core.config import Settings
from app.iam.passwords import hash_password
from app.iam.permissions import Level, ResourceType
from app.iam.ports import NewUser, UserStatus
from app.iam.resources import ResourceRef
from tests.helpers.iam_app import IamTestApp, LoggedIn, build_iam_app
from tests.helpers.iam_users_support import (
    AGENT,
    KB,
    ROUTERS,
    USER_ADMIN,
    USERS_URL,
    bind,
    grant,
    grant_keys,
    group_subject,
    new_group,
    new_role,
    rows_of,
    user_subject,
    user_url,
)

pytestmark = pytest.mark.unit

USER = "user"


@pytest.fixture
async def h(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    async with build_iam_app(*ROUTERS, settings=test_settings) as harness:
        yield harness


@pytest.fixture
async def admin(h: IamTestApp) -> LoggedIn:
    return await h.login_as("admin", permissions=USER_ADMIN)


def own(h: IamTestApp, resource_type: ResourceType, resource_id: str, owner_id: str | None) -> None:
    """登记一个资源；owner_id 为 None 表示无所有者资源（工具、模型）。"""
    h.resolver(resource_type).add(ResourceRef(resource_type, resource_id, owner_id, resource_id))


def owners(h: IamTestApp, resource_type: ResourceType) -> dict[str, str | None]:
    return {rid: ref.owner_id for rid, ref in h.resolver(resource_type).refs.items()}


async def test_delete_without_resources_cleans_everything(h: IamTestApp, admin: LoggedIn) -> None:
    team = await new_group(h.store, "研发")
    role = await new_role(h.store, "运营", "iam.user.read")
    bob = await h.login_as("bob", permissions={"iam.user.read"}, group_ids=[team.id])
    await bind(h.store, role.id, user_subject(bob.user.id))
    await grant(h.store, KB, "kb_other", user_subject(bob.user.id))

    resp = await admin.client.delete(user_url(bob.user.id))
    assert resp.status_code == HTTPStatus.NO_CONTENT
    assert resp.content == b""
    assert await h.store.get_user(bob.user.id) is None
    [deleted] = await h.store.list_users_by_ids([bob.user.id], include_deleted=True)
    assert deleted.deleted_at is not None
    assert await h.store.list_user_group_ids(bob.user.id) == frozenset()
    assert await h.store.list_user_roles([bob.user.id]) == {bob.user.id: []}
    assert await grant_keys(h.store, KB, "kb_other") == set()
    assert await h.sessions.list_user_sessions(bob.user.id) == []
    assert (await bob.client.get(user_url(bob.user.id))).status_code == HTTPStatus.UNAUTHORIZED
    [row] = rows_of(h.audit, "iam.user.delete")
    assert (row.resource_type, row.resource_id, row.resource_name) == (USER, bob.user.id, "bob")
    assert row.summary == {
        "username": "bob",
        "transfer_to": None,
        "transferred": {},
        "revoked_sessions": 1,
    }


async def test_delete_with_resources_and_no_transfer_is_409_and_changes_nothing(
    h: IamTestApp, admin: LoggedIn
) -> None:
    team = await new_group(h.store, "研发")
    bob = await h.login_as("bob", permissions={"iam.user.read"}, group_ids=[team.id])
    own(h, KB, "kb_1", bob.user.id)
    own(h, KB, "kb_2", bob.user.id)
    own(h, AGENT, "agt_1", bob.user.id)
    own(h, ResourceType.TOOL, "tool_1", None)
    await grant(h.store, KB, "kb_3", user_subject(bob.user.id))

    resp = await admin.client.delete(user_url(bob.user.id))
    assert resp.status_code == HTTPStatus.CONFLICT
    body = resp.json()
    assert body["code"] == "TRANSFER_REQUIRED"
    assert body["detail"] == "名下还有 3 个资源（知识库 2、智能体 1），需要转移给其他用户后才能删除"
    assert await h.store.get_user(bob.user.id) is not None
    assert await h.store.list_user_group_ids(bob.user.id) == {team.id}
    assert await grant_keys(h.store, KB, "kb_3") == {(USER, bob.user.id, int(Level.VIEW))}
    assert owners(h, KB) == {"kb_1": bob.user.id, "kb_2": bob.user.id}
    assert len(await h.sessions.list_user_sessions(bob.user.id)) == 1
    assert h.audit.rows == []


async def test_delete_with_transfer_moves_resources_and_drops_new_owner_grants(
    h: IamTestApp, admin: LoggedIn
) -> None:
    team = await new_group(h.store, "研发")
    bob = await h.login_as("bob", permissions={"iam.user.read"}, group_ids=[team.id])
    carol = await h.create_user("carol")
    dave = await h.create_user("dave")
    own(h, KB, "kb_1", bob.user.id)
    own(h, KB, "kb_2", bob.user.id)
    own(h, KB, "kb_carol", carol.id)
    own(h, AGENT, "agt_1", bob.user.id)
    # 新所有者原有的授权行在转移后被所有者身份覆盖，应当删掉；别人的、部门的、无关资源上的保留
    await grant(h.store, KB, "kb_1", user_subject(carol.id), Level.EDIT)
    await grant(h.store, AGENT, "agt_1", user_subject(carol.id), Level.USE)
    await grant(h.store, KB, "kb_1", user_subject(dave.id), Level.VIEW)
    await grant(h.store, KB, "kb_1", group_subject(team.id), Level.USE)
    await grant(h.store, KB, "kb_other", user_subject(carol.id), Level.VIEW)
    await grant(h.store, KB, "kb_2", user_subject(bob.user.id), Level.MANAGE)

    resp = await admin.client.delete(user_url(bob.user.id), params={"transfer_to": carol.id})
    assert resp.status_code == HTTPStatus.NO_CONTENT
    assert owners(h, KB) == {"kb_1": carol.id, "kb_2": carol.id, "kb_carol": carol.id}
    assert owners(h, AGENT) == {"agt_1": carol.id}
    assert await grant_keys(h.store, KB, "kb_1") == {
        (USER, dave.id, int(Level.VIEW)),
        ("group", team.id, int(Level.USE)),
    }
    assert await grant_keys(h.store, AGENT, "agt_1") == set()
    assert await grant_keys(h.store, KB, "kb_other") == {(USER, carol.id, int(Level.VIEW))}
    assert await grant_keys(h.store, KB, "kb_2") == set()
    assert await h.store.get_user(bob.user.id) is None
    assert await h.store.list_user_group_ids(bob.user.id) == frozenset()
    assert await h.sessions.list_user_sessions(bob.user.id) == []
    [row] = rows_of(h.audit, "iam.user.delete")
    assert row.summary == {
        "username": "bob",
        "transfer_to": carol.id,
        "transferred": {"knowledge_base": 2, "agent": 1},
        "revoked_sessions": 1,
    }


async def test_delete_with_transfer_and_nothing_owned_is_fine(
    h: IamTestApp, admin: LoggedIn
) -> None:
    bob = await h.create_user("bob")
    carol = await h.create_user("carol")
    resp = await admin.client.delete(user_url(bob.id), params={"transfer_to": carol.id})
    assert resp.status_code == HTTPStatus.NO_CONTENT
    [row] = rows_of(h.audit, "iam.user.delete")
    assert row.summary["transferred"] == {}


@pytest.mark.parametrize("target", ["self", "missing", "disabled", "deleted"])
async def test_delete_rejects_bad_transfer_target_before_any_write(
    h: IamTestApp, admin: LoggedIn, target: str
) -> None:
    bob = await h.create_user("bob")
    gone = await h.create_user("gone")
    off = await h.create_user("off")
    await h.store.update_user(off.id, {"status": UserStatus.DISABLED})
    await h.store.soft_delete_user(gone.id, datetime.now(UTC))
    own(h, KB, "kb_1", bob.id)
    transfer_to = {"self": bob.id, "missing": "usr_missing", "disabled": off.id, "deleted": gone.id}

    params = {"transfer_to": transfer_to[target]}
    resp = await admin.client.delete(user_url(bob.id), params=params)
    assert resp.status_code == HTTPStatus.BAD_REQUEST
    assert (resp.json()["code"], resp.json()["title"]) == (
        "INVALID_TRANSFER_TARGET",
        "转移对象无效",
    )
    assert owners(h, KB) == {"kb_1": bob.id}
    assert await h.store.get_user(bob.id) is not None
    assert h.audit.rows == []


async def test_deleted_username_can_be_reused(h: IamTestApp, admin: LoggedIn) -> None:
    bob = await h.create_user("bob")
    assert (await admin.client.delete(user_url(bob.id))).status_code == HTTPStatus.NO_CONTENT
    resp = await admin.client.post(USERS_URL, json={"username": "bob", "display_name": "新 Bob"})
    assert resp.status_code == HTTPStatus.CREATED
    assert resp.json()["user"]["id"] != bob.id
    # 被删的用户不出现在列表里，同名的新用户出现
    listed = (await admin.client.get(USERS_URL, params={"q": "bob"})).json()["items"]
    assert [item["display_name"] for item in listed] == ["新 Bob"]


async def test_delete_missing_or_already_deleted_user_is_404(
    h: IamTestApp, admin: LoggedIn
) -> None:
    bob = await h.store.create_user(
        NewUser(username="bob", display_name="Bob", password_hash=await hash_password("x" * 20))
    )
    assert (await admin.client.delete(user_url(bob.id))).status_code == HTTPStatus.NO_CONTENT
    for user_id in (bob.id, "usr_missing"):
        resp = await admin.client.delete(user_url(user_id))
        assert resp.status_code == HTTPStatus.NOT_FOUND
        assert resp.json()["code"] == "USER_NOT_FOUND"
    assert len(rows_of(h.audit, "iam.user.delete")) == 1
