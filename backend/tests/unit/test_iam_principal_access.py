"""有效权限的兜底与批量计算（设计 2.1、2.5、2.6）。

- 经部门（含上级）得到的角色权限只认可授予部门的码，超级管理员角色经部门一律不算：服务层绑定、
  改角色时已经按这条规则检查过，这里模拟数据层不一致（并发写入、手工改库），确认不会多给权限；
- 绑定给本人的角色照常全部生效；
- load_combined_access 是一批用户有效权限的并集，查询次数与人数无关，层级检查据此一次判断。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection
from datetime import UTC, datetime

import pytest

from app.iam.permissions import (
    GROUP_BINDABLE_PERMISSIONS,
    PERMISSION_CODES,
    SUPER_ADMIN_ROLE_ID,
    Subject,
    SubjectType,
)
from app.iam.ports import BindingRecord, GroupRecord, NewGroup, NewRole, NewUser, RoleRecord
from app.iam.principal import (
    NO_ACCESS,
    Principal,
    StorePrincipalLoader,
    can_manage_account,
    load_combined_access,
    load_effective_access,
)
from tests.helpers.iam_memory_store import InMemoryIamStore

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
PERSONAL_ONLY = "iam.user.delete"


def group_of(group_id: str) -> Subject:
    return Subject(SubjectType.GROUP, group_id)


def user_of(user_id: str) -> Subject:
    return Subject(SubjectType.USER, user_id)


class RogueBindingStore(InMemoryIamStore):
    """某个部门上多出一条超级管理员绑定：正常写入会被拒绝，这里模拟数据层已经不一致。"""

    def __init__(self) -> None:
        super().__init__()
        self.rogue_group: str | None = None

    async def list_roles_for_subjects(self, subjects: Collection[Subject]) -> list[RoleRecord]:
        roles = await super().list_roles_for_subjects(subjects)
        if self.rogue_group is not None and group_of(self.rogue_group) in subjects:
            super_admin = await self.get_role(SUPER_ADMIN_ROLE_ID)
            assert super_admin is not None
            roles.append(super_admin)
        return roles


class CountingStore(InMemoryIamStore):
    """记下每个读方法被调用的次数。"""

    def __init__(self) -> None:
        super().__init__()
        self.calls: Counter[str] = Counter()

    async def list_groups_for_users(
        self, user_ids: Collection[str]
    ) -> dict[str, list[GroupRecord]]:
        self.calls["list_groups_for_users"] += 1
        return await super().list_groups_for_users(user_ids)

    async def list_ancestor_group_ids(self, group_ids: Collection[str]) -> frozenset[str]:
        self.calls["list_ancestor_group_ids"] += 1
        return await super().list_ancestor_group_ids(group_ids)

    async def list_roles_for_subjects(self, subjects: Collection[Subject]) -> list[RoleRecord]:
        self.calls["list_roles_for_subjects"] += 1
        return await super().list_roles_for_subjects(subjects)


async def new_user(store: InMemoryIamStore, username: str, *group_ids: str) -> str:
    user = await store.create_user(
        NewUser(username=username, display_name=username, password_hash="!")
    )
    if group_ids:
        await store.set_user_groups(user.id, group_ids)
    return user.id


async def new_role(store: InMemoryIamStore, name: str, *codes: str) -> str:
    role = await store.create_role(NewRole(name=name, description="", permissions=frozenset(codes)))
    return role.id


async def bind(store: InMemoryIamStore, role_id: str, subject: Subject) -> None:
    """直接写存储，绕过服务层的部门绑定检查。"""
    await store.add_role_binding(BindingRecord(role_id, subject, None, T0))


async def test_group_roles_only_grant_group_bindable_codes() -> None:
    store = InMemoryIamStore()
    parent = await store.create_group(NewGroup(name="总部"))
    team = await store.create_group(NewGroup(name="销售", parent_id=parent.id))
    member = await new_user(store, "sales01", team.id)
    role = await new_role(store, "销售工具", "agent.create", PERSONAL_ONLY)
    await bind(store, role, group_of(parent.id))

    access = await load_effective_access(store, member)
    assert access.permissions == {"agent.create"}
    assert access.group_ids == {team.id, parent.id}
    assert access.is_super_admin is False


async def test_personal_roles_keep_every_code() -> None:
    store = InMemoryIamStore()
    team = await store.create_group(NewGroup(name="销售"))
    member = await new_user(store, "sales01", team.id)
    role = await new_role(store, "销售工具", "agent.create", PERSONAL_ONLY)
    await bind(store, role, user_of(member))
    await bind(store, role, group_of(team.id))

    access = await load_effective_access(store, member)
    assert access.permissions == {"agent.create", PERSONAL_ONLY}


async def test_super_admin_role_via_group_does_not_count() -> None:
    store = RogueBindingStore()
    team = await store.create_group(NewGroup(name="总办"))
    member = await new_user(store, "clerk", team.id)
    store.rogue_group = team.id

    access = await load_effective_access(store, member)
    assert (access.is_super_admin, access.permissions) == (False, frozenset())
    principal = await StorePrincipalLoader(store).load_principal(member)
    assert principal is not None
    assert principal.is_super_admin is False
    assert principal.effective_permissions() == frozenset()


async def test_super_admin_bound_to_the_user_still_counts() -> None:
    store = InMemoryIamStore()
    root = await new_user(store, "root")
    await bind(store, SUPER_ADMIN_ROLE_ID, user_of(root))
    principal = await StorePrincipalLoader(store).load_principal(root)
    assert principal is not None
    assert principal.is_super_admin is True
    assert principal.effective_permissions() == PERMISSION_CODES


async def test_combined_access_is_the_union_of_the_batch() -> None:
    store = InMemoryIamStore()
    team = await store.create_group(NewGroup(name="研发"))
    reader = await new_user(store, "reader")
    builder = await new_user(store, "builder", team.id)
    root = await new_user(store, "root")
    await bind(store, await new_role(store, "只读", "model.read"), user_of(reader))
    await bind(
        store, await new_role(store, "搭建", "agent.create", PERSONAL_ONLY), group_of(team.id)
    )
    await bind(store, SUPER_ADMIN_ROLE_ID, user_of(root))

    pair = await load_combined_access(store, [reader, builder, reader])
    assert (pair.permissions, pair.is_super_admin) == ({"model.read", "agent.create"}, False)
    assert pair.group_ids == {team.id}
    assert (await load_combined_access(store, [reader, root])).is_super_admin is True
    assert await load_combined_access(store, []) == NO_ACCESS

    def actor(*codes: str) -> Principal:
        return Principal("usr_actor", "actor", "actor", permissions=frozenset(codes))

    # 能管理并集 ⇔ 能管理其中每一个
    assert can_manage_account(actor("model.read", "agent.create"), pair) is True
    assert can_manage_account(actor("model.read"), pair) is False
    assert can_manage_account(actor(*GROUP_BINDABLE_PERMISSIONS, "model.read"), pair) is True


@pytest.mark.parametrize("size", [1, 6])
async def test_combined_access_query_count_does_not_grow(size: int) -> None:
    store = CountingStore()
    team = await store.create_group(NewGroup(name="研发"))
    await bind(store, await new_role(store, "搭建", "agent.create"), group_of(team.id))
    users = [await new_user(store, f"user{n}", team.id) for n in range(size)]
    store.calls.clear()
    await load_combined_access(store, users)
    assert store.calls == {
        "list_groups_for_users": 1,
        "list_ancestor_group_ids": 1,
        "list_roles_for_subjects": 2,
    }
