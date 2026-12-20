"""部门与成员管理接口（设计 2.7、5.3）：建、改名、移动、删除、成员增删与列表。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.iam.permissions import Level
from app.iam.ports import GroupRecord
from tests.helpers.iam_app import IamTestApp, LoggedIn, build_iam_app
from tests.helpers.iam_users_support import (
    GROUP_ADMIN,
    GROUPS_URL,
    KB,
    ROUTERS,
    bind,
    denials,
    grant,
    grant_keys,
    group_subject,
    group_url,
    new_group,
    new_role,
    rows_of,
)

pytestmark = pytest.mark.unit

GROUP_OUT_FIELDS = {"id", "name", "parent_id", "sort_order", "member_count"}


@pytest.fixture
async def h(test_settings: Settings) -> AsyncIterator[IamTestApp]:
    async with build_iam_app(*ROUTERS, settings=test_settings) as harness:
        yield harness


@pytest.fixture
async def admin(h: IamTestApp) -> LoggedIn:
    return await h.login_as("admin", permissions=GROUP_ADMIN)


async def must_group(h: IamTestApp, group_id: str) -> GroupRecord:
    group = await h.store.get_group(group_id)
    assert group is not None
    return group


# ---------------------------------------------------------------- 列表与新建


async def test_list_groups_with_direct_member_counts(h: IamTestApp, admin: LoggedIn) -> None:
    root = await new_group(h.store, "总部")
    child = await new_group(h.store, "研发", root.id, sort_order=2)
    await h.create_user("alice", group_ids=[root.id])
    await h.create_user("bob", group_ids=[child.id])
    gone = await h.create_user("gone", group_ids=[child.id])
    await h.store.soft_delete_user(gone.id, datetime.now(UTC))

    resp = await admin.client.get(GROUPS_URL)
    assert resp.status_code == HTTPStatus.OK
    groups = {g["id"]: g for g in resp.json()}
    assert set(groups[root.id]) == GROUP_OUT_FIELDS
    # 直属成员数：不含下级部门的人，不含已删除的人
    assert groups[root.id]["member_count"] == 1
    assert groups[child.id] == {
        "id": child.id,
        "name": "研发",
        "parent_id": root.id,
        "sort_order": 2,
        "member_count": 1,
    }


async def test_create_group_top_level_and_child(h: IamTestApp, admin: LoggedIn) -> None:
    resp = await admin.client.post(GROUPS_URL, json={"name": " 总部 "})
    assert resp.status_code == HTTPStatus.CREATED
    root = resp.json()
    assert (root["name"], root["parent_id"], root["sort_order"], root["member_count"]) == (
        "总部",
        None,
        0,
        0,
    )
    payload = {"name": "研发", "parent_id": root["id"], "sort_order": 3}
    resp = await admin.client.post(GROUPS_URL, json=payload)
    assert resp.status_code == HTTPStatus.CREATED
    child = resp.json()
    assert (child["parent_id"], child["sort_order"]) == (root["id"], 3)
    rows = rows_of(h.audit, "iam.group.create")
    assert [(r.category, r.resource_type, r.resource_name) for r in rows] == [
        ("iam", "group", "总部"),
        ("iam", "group", "研发"),
    ]
    assert rows[1].resource_id == child["id"]
    assert rows[1].summary == {"name": "研发", "parent_id": root["id"], "sort_order": 3}


async def test_create_duplicate_sibling_name_is_409(h: IamTestApp, admin: LoggedIn) -> None:
    root = await new_group(h.store, "总部")
    await new_group(h.store, "研发", root.id)
    resp = await admin.client.post(GROUPS_URL, json={"name": "研发", "parent_id": root.id})
    assert resp.status_code == HTTPStatus.CONFLICT
    assert resp.json()["code"] == "GROUP_NAME_TAKEN"
    # 不同上级下可以同名
    resp = await admin.client.post(GROUPS_URL, json={"name": "研发"})
    assert resp.status_code == HTTPStatus.CREATED
    assert len(rows_of(h.audit, "iam.group.create")) == 1


async def test_create_under_missing_parent_is_404(h: IamTestApp, admin: LoggedIn) -> None:
    resp = await admin.client.post(GROUPS_URL, json={"name": "研发", "parent_id": "grp_missing"})
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert resp.json()["code"] == "GROUP_NOT_FOUND"
    assert await h.store.list_groups() == []


@pytest.mark.parametrize(
    "payload",
    [
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 129},
        {"name": "a", "sort_order": 1_000_001},
        {"name": "a", "sort_order": "x"},
        {},
    ],
)
async def test_create_rejects_invalid_fields(
    h: IamTestApp, admin: LoggedIn, payload: dict[str, Any]
) -> None:
    resp = await admin.client.post(GROUPS_URL, json=payload)
    assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


# ---------------------------------------------------------------- 改名与移动


async def test_rename_and_reorder(h: IamTestApp, admin: LoggedIn) -> None:
    group = await new_group(h.store, "研发")
    await h.create_user("alice", group_ids=[group.id])
    resp = await admin.client.patch(group_url(group.id), json={"name": "研发中心", "sort_order": 5})
    assert resp.status_code == HTTPStatus.OK
    body = resp.json()
    assert (body["name"], body["sort_order"], body["member_count"]) == ("研发中心", 5, 1)
    [row] = rows_of(h.audit, "iam.group.update")
    assert row.resource_name == "研发中心"
    assert row.summary == {
        "fields": ["name", "sort_order"],
        "before": {"name": "研发", "sort_order": 0},
        "after": {"name": "研发中心", "sort_order": 5},
    }
    assert rows_of(h.audit, "iam.group.move") == []


async def test_rename_to_sibling_name_is_409(h: IamTestApp, admin: LoggedIn) -> None:
    await new_group(h.store, "市场")
    group = await new_group(h.store, "研发")
    resp = await admin.client.patch(group_url(group.id), json={"name": "市场"})
    assert resp.status_code == HTTPStatus.CONFLICT
    assert resp.json()["code"] == "GROUP_NAME_TAKEN"


async def test_patch_without_parent_id_does_not_move(h: IamTestApp, admin: LoggedIn) -> None:
    root = await new_group(h.store, "总部")
    child = await new_group(h.store, "研发", root.id)
    resp = await admin.client.patch(group_url(child.id), json={"name": "研发部"})
    assert resp.json()["parent_id"] == root.id
    # 与现在相同的上级也不算移动
    resp = await admin.client.patch(group_url(child.id), json={"parent_id": root.id})
    assert resp.json()["parent_id"] == root.id
    assert rows_of(h.audit, "iam.group.move") == []


async def test_move_under_another_parent_and_to_top(h: IamTestApp, admin: LoggedIn) -> None:
    root = await new_group(h.store, "总部")
    other = await new_group(h.store, "分部")
    child = await new_group(h.store, "研发", root.id)

    resp = await admin.client.patch(group_url(child.id), json={"parent_id": other.id})
    assert resp.status_code == HTTPStatus.OK
    assert resp.json()["parent_id"] == other.id
    assert child.id in await h.store.list_descendant_group_ids(other.id)
    assert child.id not in await h.store.list_descendant_group_ids(root.id)
    resp = await admin.client.patch(group_url(child.id), json={"parent_id": None})
    assert resp.status_code == HTTPStatus.OK
    assert resp.json()["parent_id"] is None
    assert (await must_group(h, child.id)).parent_id is None
    moves = [row.summary for row in rows_of(h.audit, "iam.group.move")]
    assert moves == [
        {
            "fields": ["parent_id"],
            "before": {"parent_id": root.id},
            "after": {"parent_id": other.id},
            "affected_members": 0,
        },
        {
            "fields": ["parent_id"],
            "before": {"parent_id": other.id},
            "after": {"parent_id": None},
            "affected_members": 0,
        },
    ]
    assert rows_of(h.audit, "iam.group.update") == []


@pytest.mark.parametrize("target", ["self", "child", "grandchild"])
async def test_move_into_own_subtree_is_409(h: IamTestApp, admin: LoggedIn, target: str) -> None:
    root = await new_group(h.store, "总部")
    child = await new_group(h.store, "研发", root.id)
    grandchild = await new_group(h.store, "平台", child.id)
    parent_id = {"self": root.id, "child": child.id, "grandchild": grandchild.id}[target]

    resp = await admin.client.patch(group_url(root.id), json={"parent_id": parent_id})
    assert resp.status_code == HTTPStatus.CONFLICT
    assert resp.json()["code"] == "GROUP_CYCLE"
    assert (await must_group(h, root.id)).parent_id is None
    assert h.audit.rows == []


async def test_move_next_to_same_name_is_409(h: IamTestApp, admin: LoggedIn) -> None:
    root = await new_group(h.store, "总部")
    await new_group(h.store, "研发", root.id)
    other = await new_group(h.store, "研发")
    resp = await admin.client.patch(group_url(other.id), json={"parent_id": root.id})
    assert resp.status_code == HTTPStatus.CONFLICT
    assert resp.json()["code"] == "GROUP_NAME_TAKEN"


async def test_rename_and_move_in_one_request(h: IamTestApp, admin: LoggedIn) -> None:
    root = await new_group(h.store, "总部")
    await new_group(h.store, "研发", root.id)
    other = await new_group(h.store, "研发")
    # 新上级下已有旧名字：先改名再移动，不应误报重名
    payload = {"name": "研发二部", "parent_id": root.id}
    resp = await admin.client.patch(group_url(other.id), json=payload)
    assert resp.status_code == HTTPStatus.OK
    assert (resp.json()["name"], resp.json()["parent_id"]) == ("研发二部", root.id)
    assert h.audit.actions() == ["iam.group.update", "iam.group.move"]


async def test_move_under_missing_parent_is_404(h: IamTestApp, admin: LoggedIn) -> None:
    group = await new_group(h.store, "研发")
    resp = await admin.client.patch(group_url(group.id), json={"parent_id": "grp_missing"})
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert resp.json()["code"] == "GROUP_NOT_FOUND"


async def test_patch_missing_group_is_404(h: IamTestApp, admin: LoggedIn) -> None:
    resp = await admin.client.patch(group_url("grp_missing"), json={"name": "x"})
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert resp.json()["code"] == "GROUP_NOT_FOUND"


# ---------------------------------------------------------------- 删除


async def test_delete_group_drops_its_bindings_and_grants(h: IamTestApp, admin: LoggedIn) -> None:
    group = await new_group(h.store, "研发")
    keep = await new_group(h.store, "市场")
    role = await new_role(h.store, "搭建", "knowledge.create")
    await bind(h.store, role.id, group_subject(group.id))
    await bind(h.store, role.id, group_subject(keep.id))
    await grant(h.store, KB, "kb_1", group_subject(group.id), Level.EDIT)
    await grant(h.store, KB, "kb_1", group_subject(keep.id), Level.VIEW)

    resp = await admin.client.delete(group_url(group.id))
    assert resp.status_code == HTTPStatus.NO_CONTENT
    assert resp.content == b""
    assert await h.store.get_group(group.id) is None
    bound = [b.subject.id for b in await h.store.list_role_bindings(role.id)]
    assert bound == [keep.id]
    assert await grant_keys(h.store, KB, "kb_1") == {("group", keep.id, int(Level.VIEW))}
    [row] = rows_of(h.audit, "iam.group.delete")
    assert (row.resource_id, row.resource_name) == (group.id, "研发")
    assert row.summary == {"name": "研发", "parent_id": None, "role_bindings": 1, "grants": 1}


@pytest.mark.parametrize("content", ["child", "member"])
async def test_delete_non_empty_group_is_409(h: IamTestApp, admin: LoggedIn, content: str) -> None:
    group = await new_group(h.store, "研发")
    role = await new_role(h.store, "搭建", "knowledge.create")
    await bind(h.store, role.id, group_subject(group.id))
    if content == "child":
        await new_group(h.store, "平台", group.id)
    else:
        await h.create_user("alice", group_ids=[group.id])

    resp = await admin.client.delete(group_url(group.id))
    assert resp.status_code == HTTPStatus.CONFLICT
    body = resp.json()
    assert body["code"] == "GROUP_NOT_EMPTY"
    expected = (
        "下级部门 1 个，直属成员 0 人" if content == "child" else "下级部门 0 个，直属成员 1 人"
    )
    assert body["detail"] == expected
    assert await h.store.get_group(group.id) is not None
    assert len(await h.store.list_role_bindings(role.id)) == 1
    assert h.audit.rows == []


async def test_delete_group_with_only_deleted_members(h: IamTestApp, admin: LoggedIn) -> None:
    group = await new_group(h.store, "研发")
    gone = await h.create_user("gone", group_ids=[group.id])
    await h.store.soft_delete_user(gone.id, datetime.now(UTC))
    resp = await admin.client.delete(group_url(group.id))
    assert resp.status_code == HTTPStatus.NO_CONTENT


async def test_delete_missing_group_is_404(h: IamTestApp, admin: LoggedIn) -> None:
    resp = await admin.client.delete(group_url("grp_missing"))
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert resp.json()["code"] == "GROUP_NOT_FOUND"


# ---------------------------------------------------------------- 成员


async def test_member_list_direct_and_with_descendants(h: IamTestApp, admin: LoggedIn) -> None:
    root = await new_group(h.store, "总部")
    child = await new_group(h.store, "研发", root.id)
    alice = await h.create_user("alice", display_name="Alice", group_ids=[root.id])
    await h.create_user("bob", display_name="Bob", group_ids=[child.id])

    resp = await admin.client.get(group_url(root.id, "members"))
    assert resp.status_code == HTTPStatus.OK
    body = resp.json()
    assert body["items"] == [
        {"id": alice.id, "username": "alice", "display_name": "Alice", "status": "active"}
    ]
    assert (body["total"], body["has_more"], body["next_cursor"]) == (1, False, None)
    params = {"include_descendants": "true"}
    body = (await admin.client.get(group_url(root.id, "members"), params=params)).json()
    assert {item["username"] for item in body["items"]} == {"alice", "bob"}
    params = {"include_descendants": "true", "q": "BO"}
    body = (await admin.client.get(group_url(root.id, "members"), params=params)).json()
    assert [item["username"] for item in body["items"]] == ["bob"]


async def test_member_list_pages(h: IamTestApp, admin: LoggedIn) -> None:
    group = await new_group(h.store, "研发")
    users = [await h.create_user(f"user{i}", group_ids=[group.id]) for i in range(3)]
    expected = [u.id for u in sorted(users, key=lambda u: (u.created_at, u.id), reverse=True)]
    first = (await admin.client.get(group_url(group.id, "members"), params={"limit": 2})).json()
    assert (first["has_more"], first["total"]) == (True, 3)
    params = {"limit": 2, "cursor": first["next_cursor"]}
    second = (await admin.client.get(group_url(group.id, "members"), params=params)).json()
    assert second["has_more"] is False
    assert [item["id"] for item in first["items"] + second["items"]] == expected


async def test_member_list_of_missing_group_is_404(h: IamTestApp, admin: LoggedIn) -> None:
    resp = await admin.client.get(group_url("grp_missing", "members"))
    assert resp.status_code == HTTPStatus.NOT_FOUND


async def test_add_members_in_one_batch(h: IamTestApp, admin: LoggedIn) -> None:
    group = await new_group(h.store, "研发")
    alice = await h.create_user("alice", group_ids=[group.id])
    bob = await h.create_user("bob")
    carol = await h.create_user("carol")

    payload = {"user_ids": [alice.id, bob.id, carol.id, bob.id]}
    resp = await admin.client.post(group_url(group.id, "members"), json=payload)
    assert resp.status_code == HTTPStatus.NO_CONTENT
    assert resp.content == b""
    for user in (alice, bob, carol):
        assert group.id in await h.store.list_user_group_ids(user.id)
    [row] = rows_of(h.audit, "iam.group.member.add")
    assert (row.resource_type, row.resource_id, row.resource_name) == ("group", group.id, "研发")
    assert row.summary == {"user_ids": [alice.id, bob.id, carol.id], "added": 2}


async def test_add_unknown_or_deleted_users_is_400_and_adds_nobody(
    h: IamTestApp, admin: LoggedIn
) -> None:
    group = await new_group(h.store, "研发")
    bob = await h.create_user("bob")
    gone = await h.create_user("gone")
    await h.store.soft_delete_user(gone.id, datetime.now(UTC))

    payload = {"user_ids": [bob.id, "usr_missing", gone.id]}
    resp = await admin.client.post(group_url(group.id, "members"), json=payload)
    assert resp.status_code == HTTPStatus.BAD_REQUEST
    body = resp.json()
    assert body["code"] == "USER_NOT_FOUND"
    assert "usr_missing" in body["detail"]
    assert gone.id in body["detail"]
    assert bob.id not in body["detail"]
    assert await h.store.list_user_group_ids(bob.id) == frozenset()
    assert h.audit.rows == []


async def test_add_members_to_missing_group_is_404(h: IamTestApp, admin: LoggedIn) -> None:
    bob = await h.create_user("bob")
    payload = {"user_ids": [bob.id]}
    resp = await admin.client.post(group_url("grp_missing", "members"), json=payload)
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert resp.json()["code"] == "GROUP_NOT_FOUND"


@pytest.mark.parametrize("payload", [{"user_ids": []}, {"user_ids": ["u"] * 201}, {}])
async def test_add_members_rejects_bad_body(
    h: IamTestApp, admin: LoggedIn, payload: dict[str, Any]
) -> None:
    group = await new_group(h.store, "研发")
    resp = await admin.client.post(group_url(group.id, "members"), json=payload)
    assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


async def test_remove_member(h: IamTestApp, admin: LoggedIn) -> None:
    root = await new_group(h.store, "总部")
    child = await new_group(h.store, "研发", root.id)
    alice = await h.create_user("alice", group_ids=[root.id, child.id])

    resp = await admin.client.delete(group_url(root.id, "members", alice.id))
    assert resp.status_code == HTTPStatus.NO_CONTENT
    assert await h.store.list_user_group_ids(alice.id) == {child.id}
    [row] = rows_of(h.audit, "iam.group.member.remove")
    assert row.summary == {"user_id": alice.id}
    # 只是下级部门的成员、或者已经不在部门里：404
    resp = await admin.client.delete(group_url(root.id, "members", alice.id))
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert resp.json()["code"] == "MEMBER_NOT_FOUND"
    resp = await admin.client.delete(group_url("grp_missing", "members", alice.id))
    assert resp.json()["code"] == "GROUP_NOT_FOUND"


# ---------------------------------------------------------------- 不能调整自己的部门


async def test_cannot_add_self_to_group(h: IamTestApp, admin: LoggedIn) -> None:
    group = await new_group(h.store, "研发")
    role = await new_role(h.store, "管理员组", "iam.user.delete")
    await bind(h.store, role.id, group_subject(group.id))
    bob = await h.create_user("bob")

    payload = {"user_ids": [bob.id, admin.user.id]}
    resp = await admin.client.post(group_url(group.id, "members"), json=payload)
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert resp.json()["code"] == "SELF_MODIFICATION_FORBIDDEN"
    assert await h.store.list_user_group_ids(admin.user.id) == frozenset()
    assert await h.store.list_user_group_ids(bob.id) == frozenset()
    [denial] = denials(h.audit)
    assert (denial.error_code, denial.resource_type, denial.resource_id) == (
        "SELF_MODIFICATION_FORBIDDEN",
        "group",
        group.id,
    )
    assert h.audit.rows == []


async def test_cannot_remove_self_from_group(h: IamTestApp) -> None:
    group = await new_group(h.store, "研发")
    admin = await h.login_as("admin", permissions=GROUP_ADMIN, group_ids=[group.id])
    resp = await admin.client.delete(group_url(group.id, "members", admin.user.id))
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert resp.json()["code"] == "SELF_MODIFICATION_FORBIDDEN"
    assert await h.store.list_user_group_ids(admin.user.id) == {group.id}
    assert [d.error_code for d in denials(h.audit)] == ["SELF_MODIFICATION_FORBIDDEN"]
