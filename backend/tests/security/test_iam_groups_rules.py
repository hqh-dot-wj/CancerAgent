"""部门接口的安全规则（设计 2.6、2.7）：借部门给自己提权、越级调整别人的部门。

- 移动部门会让整棵子树改继承新上级的角色和资源授权：非超级管理员不能移动自己所在的部门，
  也不能移动它的任何上级（含移到顶层），403 并记拒绝审计；超级管理员不受限；
- 成功移动的审计摘要带上整棵子树的成员数；
- 加入、移出部门的人权限不能高于操作人（含经部门得到的权限，超级管理员最高），有一个不满足就
  整批 403 TARGET_OUTRANKS_ACTOR 并记拒绝审计；目标的权限一次批量读，查询次数与人数无关。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator, Collection
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.iam.permissions import SUPER_ADMIN_ROLE_ID, Subject
from app.iam.ports import GroupRecord, RoleRecord
from app.iam.principal import load_effective_access
from tests.helpers.iam_app import IamTestApp, LoggedIn, build_iam_app
from tests.helpers.iam_memory_store import InMemoryIamStore
from tests.helpers.iam_users_support import (
    GROUP_ADMIN,
    ROUTERS,
    bind,
    denials,
    group_subject,
    group_url,
    new_group,
    new_role,
    rows_of,
    user_subject,
)

pytestmark = pytest.mark.security

SELF_FORBIDDEN = "SELF_MODIFICATION_FORBIDDEN"
OUTRANKS = "TARGET_OUTRANKS_ACTOR"


class CountingStore(InMemoryIamStore):
    """记下按主体批量取角色的次数（有效权限计算里最内层的那次查询）。"""

    def __init__(self) -> None:
        super().__init__()
        self.calls: Counter[str] = Counter()

    async def list_roles_for_subjects(self, subjects: Collection[Subject]) -> list[RoleRecord]:
        self.calls["list_roles_for_subjects"] += 1
        return await super().list_roles_for_subjects(subjects)


@pytest.fixture
async def h(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    async with build_iam_app(*ROUTERS, settings=test_settings, store=CountingStore()) as harness:
        yield harness


def rule_summary(summary: dict[str, Any] | None) -> dict[str, Any]:
    """拒绝审计的摘要去掉请求方法和路由（record_denial 统一加上的），只看规则自己写的部分。"""
    return {k: v for k, v in (summary or {}).items() if k not in {"method", "path"}}


async def parent_of(h: IamTestApp, group_id: str) -> str | None:
    group = await h.store.get_group(group_id)
    assert group is not None
    return group.parent_id


async def tree(h: IamTestApp) -> tuple[GroupRecord, GroupRecord, GroupRecord]:
    """总部 → 销售部 → 华东组；外加一个无关的顶层部门「研发」。返回（总部, 销售部, 华东组）。"""
    root = await new_group(h.store, "总部")
    sales = await new_group(h.store, "销售部", root.id)
    east = await new_group(h.store, "华东组", sales.id)
    return root, sales, east


async def move(actor: LoggedIn, group_id: str, parent_id: str | None) -> tuple[int, str | None]:
    resp = await actor.client.patch(group_url(group_id), json={"parent_id": parent_id})
    code = None if resp.is_success else resp.json()["code"]
    return resp.status_code, code


# ---------------------------------------------------------------- 移动自己所在的部门


@pytest.mark.parametrize("moved", ["own", "parent", "grandparent"])
async def test_cannot_move_own_group_or_its_ancestors(h: IamTestApp, moved: str) -> None:
    root, sales, east = await tree(h)
    other = await new_group(h.store, "研发")
    # 新上级带角色：移过去整棵子树（含操作人）就继承它
    role = await new_role(h.store, "研发工具", "agent.create")
    await bind(h.store, role.id, group_subject(other.id))
    actor = await h.login_as("admin", permissions=GROUP_ADMIN, group_ids=[east.id])
    group = {"own": east, "parent": sales, "grandparent": root}[moved]

    resp = await actor.client.patch(group_url(group.id), json={"parent_id": other.id})
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert (resp.json()["code"], resp.json()["title"]) == (SELF_FORBIDDEN, "不能移动自己所在的部门")
    assert await parent_of(h, group.id) == group.parent_id
    assert "agent.create" not in (await load_effective_access(h.store, actor.user.id)).permissions
    assert h.audit.rows == []
    [denial] = denials(h.audit)
    assert (denial.error_code, denial.resource_type, denial.resource_id) == (
        SELF_FORBIDDEN,
        "group",
        group.id,
    )
    assert rule_summary(denial.summary) == {"parent_id": other.id, "own_group_ids": [east.id]}


async def test_cannot_move_own_group_to_top(h: IamTestApp) -> None:
    _root, sales, _east = await tree(h)
    actor = await h.login_as("admin", permissions=GROUP_ADMIN, group_ids=[sales.id])
    assert await move(actor, sales.id, None) == (HTTPStatus.FORBIDDEN, SELF_FORBIDDEN)
    assert await parent_of(h, sales.id) == sales.parent_id


async def test_self_check_comes_before_cycle_check(h: IamTestApp) -> None:
    _root, sales, east = await tree(h)
    actor = await h.login_as("admin", permissions=GROUP_ADMIN, group_ids=[east.id])
    assert await move(actor, sales.id, east.id) == (HTTPStatus.FORBIDDEN, SELF_FORBIDDEN)


async def test_can_rename_own_group_and_send_unchanged_parent(h: IamTestApp) -> None:
    root, sales, _east = await tree(h)
    actor = await h.login_as("admin", permissions=GROUP_ADMIN, group_ids=[sales.id])
    body = {"name": "销售中心", "parent_id": root.id}
    resp = await actor.client.patch(group_url(sales.id), json=body)
    assert resp.status_code == HTTPStatus.OK, resp.text
    assert resp.json()["name"] == "销售中心"
    assert denials(h.audit) == []


async def test_can_move_group_outside_own_subtree(h: IamTestApp) -> None:
    root, sales, east = await tree(h)
    other = await new_group(h.store, "研发")
    # 操作人在上级「总部」：移动下级「销售部」不改变他自己继承的东西
    actor = await h.login_as("admin", permissions=GROUP_ADMIN, group_ids=[root.id])
    both = await h.create_user("both", group_ids=[sales.id, east.id])
    await h.create_user("seller", group_ids=[sales.id])
    await h.create_user("eastern", group_ids=[east.id])
    await h.create_user("outsider", group_ids=[root.id])
    assert both.id != actor.user.id

    assert await move(actor, sales.id, other.id) == (HTTPStatus.OK, None)
    assert await parent_of(h, sales.id) == other.id
    [moved] = rows_of(h.audit, "iam.group.move")
    # 整棵子树的成员，同一人在多个部门只算一次
    assert moved.summary == {
        "fields": ["parent_id"],
        "before": {"parent_id": root.id},
        "after": {"parent_id": other.id},
        "affected_members": 3,
    }


async def test_super_admin_can_move_own_group(h: IamTestApp) -> None:
    root, sales, _east = await tree(h)
    other = await new_group(h.store, "研发")
    actor = await h.login_as("root", super_admin=True, group_ids=[sales.id])
    assert await move(actor, sales.id, other.id) == (HTTPStatus.OK, None)
    assert await move(actor, sales.id, None) == (HTTPStatus.OK, None)
    assert await parent_of(h, sales.id) is None
    assert denials(h.audit) == []
    assert root.id != sales.id


async def test_cycle_is_still_409_for_others(h: IamTestApp) -> None:
    _root, sales, east = await tree(h)
    actor = await h.login_as("admin", permissions=GROUP_ADMIN)
    assert await move(actor, sales.id, east.id) == (HTTPStatus.CONFLICT, "GROUP_CYCLE")
    assert await move(actor, sales.id, sales.id) == (HTTPStatus.CONFLICT, "GROUP_CYCLE")


# ---------------------------------------------------------------- 成员的账号层级


async def outranking_user(h: IamTestApp, kind: str) -> str:
    """造一个权限高于 GROUP_ADMIN 的人：超级管理员、本人角色多一个码、经部门多一个码。"""
    if kind == "super_admin":
        return (await h.create_user("boss", super_admin=True)).id
    if kind == "personal":
        return (await h.create_user("boss", permissions={*GROUP_ADMIN, "iam.role.manage"})).id
    team = await new_group(h.store, "知识组")
    role = await new_role(h.store, "知识库", "knowledge.create")
    await bind(h.store, role.id, group_subject(team.id))
    return (await h.create_user("boss", group_ids=[team.id])).id


KINDS = ["super_admin", "personal", "via_group"]


@pytest.mark.parametrize("kind", KINDS)
async def test_cannot_add_higher_ranked_user(h: IamTestApp, kind: str) -> None:
    group = await new_group(h.store, "总办")
    boss = await outranking_user(h, kind)
    plain = await h.create_user("plain")
    actor = await h.login_as("admin", permissions=GROUP_ADMIN)

    payload = {"user_ids": [plain.id, boss]}
    resp = await actor.client.post(group_url(group.id, "members"), json=payload)
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert resp.json()["code"] == OUTRANKS
    assert group.id not in await h.store.list_user_group_ids(plain.id)
    assert group.id not in await h.store.list_user_group_ids(boss)
    assert h.audit.rows == []
    [denial] = denials(h.audit)
    assert (denial.error_code, denial.resource_type, denial.resource_id) == (
        OUTRANKS,
        "group",
        group.id,
    )
    assert rule_summary(denial.summary) == {"user_ids": [plain.id, boss]}


@pytest.mark.parametrize("kind", KINDS)
async def test_cannot_remove_higher_ranked_member(h: IamTestApp, kind: str) -> None:
    group = await new_group(h.store, "总办")
    boss = await outranking_user(h, kind)
    await h.store.add_group_members(group.id, [boss])
    actor = await h.login_as("admin", permissions=GROUP_ADMIN)

    resp = await actor.client.delete(group_url(group.id, "members", boss))
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert resp.json()["code"] == OUTRANKS
    assert group.id in await h.store.list_user_group_ids(boss)
    assert [(d.error_code, rule_summary(d.summary)) for d in denials(h.audit)] == [
        (OUTRANKS, {"user_ids": [boss]})
    ]


async def test_can_add_and_remove_users_within_own_permissions(h: IamTestApp) -> None:
    group = await new_group(h.store, "研发")
    peer = await h.create_user("peer", permissions={"iam.group.read"})
    plain = await h.create_user("plain")
    actor = await h.login_as("admin", permissions=GROUP_ADMIN)

    resp = await actor.client.post(
        group_url(group.id, "members"), json={"user_ids": [peer.id, plain.id]}
    )
    assert resp.status_code == HTTPStatus.NO_CONTENT, resp.text
    resp = await actor.client.delete(group_url(group.id, "members", peer.id))
    assert resp.status_code == HTTPStatus.NO_CONTENT, resp.text
    assert await h.store.list_user_group_ids(plain.id) == {group.id}
    assert denials(h.audit) == []


async def test_super_admin_can_add_and_remove_super_admins(h: IamTestApp) -> None:
    group = await new_group(h.store, "总办")
    other = await h.create_user("root2", super_admin=True)
    actor = await h.login_as("root", super_admin=True)
    resp = await actor.client.post(group_url(group.id, "members"), json={"user_ids": [other.id]})
    assert resp.status_code == HTTPStatus.NO_CONTENT
    resp = await actor.client.delete(group_url(group.id, "members", other.id))
    assert resp.status_code == HTTPStatus.NO_CONTENT
    assert denials(h.audit) == []


async def test_self_check_comes_before_hierarchy(h: IamTestApp) -> None:
    group = await new_group(h.store, "总办")
    boss = await outranking_user(h, "super_admin")
    actor = await h.login_as("admin", permissions=GROUP_ADMIN)
    payload = {"user_ids": [boss, actor.user.id]}
    resp = await actor.client.post(group_url(group.id, "members"), json=payload)
    assert resp.json()["code"] == SELF_FORBIDDEN


@pytest.mark.parametrize("size", [1, 8])
async def test_hierarchy_check_reads_targets_in_one_batch(h: IamTestApp, size: int) -> None:
    group = await new_group(h.store, "研发")
    teams = [await new_group(h.store, f"组{n}") for n in range(size)]
    users = [
        (await h.create_user(f"user{n}", permissions={"iam.group.read"}, group_ids=[t.id])).id
        for n, t in enumerate(teams)
    ]
    actor = await h.login_as("admin", permissions=GROUP_ADMIN)
    store = h.store
    assert isinstance(store, CountingStore)
    store.calls.clear()
    resp = await actor.client.post(group_url(group.id, "members"), json={"user_ids": users})
    assert resp.status_code == HTTPStatus.NO_CONTENT, resp.text
    # 操作人（不在任何部门）的有效权限 1 次 + 目标的并集 2 次（本人、部门各一次批量），与人数无关
    assert store.calls["list_roles_for_subjects"] == 1 + 2


async def test_super_admin_binding_stays_a_user_binding(h: IamTestApp) -> None:
    # 前提：超级管理员角色只能绑给用户，层级检查里的「超级管理员」只看本人绑定
    boss = await h.create_user("boss", super_admin=True)
    bindings = await h.store.list_role_bindings(SUPER_ADMIN_ROLE_ID)
    assert {b.subject for b in bindings} == {user_subject(boss.id)}
