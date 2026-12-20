"""内存版 IamStore：跑存储契约，并覆盖只属于测试替身的辅助功能。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.iam.permissions import SUPER_ADMIN_ROLE_ID, Subject, SubjectType
from app.iam.ports import BindingRecord, IamStore, NewGroup, UserStatus
from tests.helpers.iam_memory_store import InMemoryIamStore
from tests.helpers.iam_store_contract import (
    CONTRACT_CASES,
    ContractCase,
    StoreHarness,
    case_id,
    new_user,
)


@pytest.mark.unit
@pytest.mark.parametrize("case", CONTRACT_CASES, ids=case_id)
async def test_memory_store_contract(case: ContractCase) -> None:
    store = InMemoryIamStore()
    await case(StoreHarness(store=store, capped=store.with_total_cap))


@pytest.mark.unit
def test_memory_store_satisfies_protocol() -> None:
    store: IamStore = InMemoryIamStore()
    assert store is not None


@pytest.mark.unit
async def test_without_default_roles() -> None:
    store = InMemoryIamStore(seed_default_roles=False)
    assert await store.list_roles() == []


@pytest.mark.unit
async def test_clock_controls_timestamps() -> None:
    now = datetime(2027, 1, 1, 8, 0, tzinfo=UTC)
    store = InMemoryIamStore(clock=lambda: now)
    user = await new_user(store, "alice")
    assert user.created_at == now and user.updated_at == now
    role = await store.get_role(SUPER_ADMIN_ROLE_ID)
    assert role is not None and role.created_at == now


@pytest.mark.unit
async def test_total_cap_view_shares_data() -> None:
    store = InMemoryIamStore()
    view = store.with_total_cap(1)
    user = await new_user(view, "alice")
    await new_user(store, "bob")
    assert await store.get_user(user.id) == user
    capped = await view.list_users_by_ids([user.id])
    assert capped == [user]


@pytest.mark.unit
async def test_seed_user_sets_status_groups_and_roles() -> None:
    store = InMemoryIamStore()
    group = await store.create_group(NewGroup(name="研发"))
    user = await store.seed_user(
        "alice",
        status=UserStatus.DISABLED,
        must_change_password=True,
        group_ids=[group.id],
        role_ids=["role_builder"],
    )
    assert user.status == UserStatus.DISABLED and user.must_change_password
    assert await store.get_user(user.id) == user
    assert await store.list_user_group_ids(user.id) == {group.id}
    roles = await store.list_user_roles([user.id])
    assert [role.id for role in roles[user.id]] == ["role_builder"]
    with pytest.raises(ValueError):
        await store.seed_user("bob", group_ids=["grp_missing"])
    with pytest.raises(ValueError):
        await store.seed_user("carol", role_ids=["role_missing"])
    assert await store.get_user_by_username("bob") is None
    assert await store.get_user_by_username("carol") is None


@pytest.mark.unit
async def test_password_changed_at_is_tracked() -> None:
    store = InMemoryIamStore()
    user = await new_user(store, "alice")
    assert store.password_changed_at(user.id) is None
    changed = datetime(2026, 12, 20, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    await store.update_user(user.id, {"password_changed_at": changed})
    assert store.password_changed_at(user.id) == changed
    stored = store.password_changed_at(user.id)
    assert stored is not None and stored.tzinfo == UTC


@pytest.mark.unit
async def test_invalid_references_raise() -> None:
    """外键类错误：SQL 实现抛 IntegrityError，内存实现抛 ValueError（契约不覆盖这一类）。"""
    store = InMemoryIamStore()
    with pytest.raises(ValueError):
        await store.create_group(NewGroup(name="研发", parent_id="grp_missing"))
    parent = await store.create_group(NewGroup(name="总部"))
    child = await store.create_group(NewGroup(name="研发", parent_id=parent.id))
    with pytest.raises(ValueError):
        await store.delete_group(parent.id)
    with pytest.raises(ValueError):
        await store.move_group(parent.id, "grp_missing")
    for new_parent in (parent.id, child.id):
        with pytest.raises(ValueError):
            await store.move_group(parent.id, new_parent)
    assert await store.list_ancestor_group_ids([child.id]) == {child.id, parent.id}
    assert await store.list_ancestor_group_ids([parent.id]) == {parent.id}
    user = await new_user(store, "alice")
    with pytest.raises(ValueError):
        await store.add_role_binding(_binding("role_missing", user.id))
    with pytest.raises(ValueError):
        await store.add_role_bindings(
            [_binding("role_builder", user.id), _binding("role_missing", user.id)]
        )
    assert await store.list_user_roles([user.id]) == {user.id: []}


def _binding(role_id: str, user_id: str) -> BindingRecord:
    return BindingRecord(role_id, Subject(SubjectType.USER, user_id), None, datetime.now(UTC))
