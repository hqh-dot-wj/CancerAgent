"""IamStore 存储契约：内存实现与 SQL 实现跑同一套用例，保证单测替身与真实存储语义一致。

用法（见 tests/unit/test_iam_store_memory.py、tests/integration/test_iam_store_pg.py）：

    @pytest.mark.parametrize("case", CONTRACT_CASES, ids=case_id)
    async def test_contract(case: ContractCase) -> None:
        store = ...  # 已预置 DEFAULT_ROLES、没有其他数据的存储
        await case(StoreHarness(store=store, capped=lambda cap: ...))

StoreHarness.capped(n) 返回共享同一份数据、total 最多数到 n 的存储，用来验证 total_capped。
新增端口方法时在这里补用例，两个实现会同时被检查。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Protocol, cast

import pytest

from app.core.errors import AppError
from app.core.pagination import CursorPayload
from app.iam.permissions import (
    DEFAULT_ROLES,
    EVERYONE,
    SUPER_ADMIN_ROLE_ID,
    Level,
    ResourceType,
    Subject,
    SubjectType,
)
from app.iam.ports import (
    BindingCounts,
    BindingRecord,
    DuplicateError,
    GrantRecord,
    GroupRecord,
    IamStore,
    LoginLocked,
    LoginReserved,
    NewGroup,
    NewRole,
    NewUser,
    PageRequest,
    RoleRecord,
    UserFilter,
    UserPatch,
    UserRecord,
    UserStatus,
)

KB = ResourceType.KNOWLEDGE_BASE
T0 = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
ALL = PageRequest(limit=100)
MAX_FAILURES = 3
LOCKED_UNTIL = T0 + timedelta(minutes=15)


@dataclass(frozen=True)
class StoreHarness:
    store: IamStore
    capped: Callable[[int], IamStore]


ContractCase = Callable[[StoreHarness], Awaitable[None]]
CONTRACT_CASES: list[ContractCase] = []


def contract(case: ContractCase) -> ContractCase:
    CONTRACT_CASES.append(case)
    return case


def case_id(case: ContractCase) -> str:
    return case.__name__


class _HasId(Protocol):
    @property
    def id(self) -> str: ...


# ---------------------------------------------------------------- 辅助


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def user_of(user_id: str) -> Subject:
    return Subject(SubjectType.USER, user_id)


def group_of(group_id: str) -> Subject:
    return Subject(SubjectType.GROUP, group_id)


def ids(records: Iterable[_HasId]) -> list[str]:
    return [record.id for record in records]


def cursor_after(user: UserRecord) -> CursorPayload:
    return CursorPayload(sort_value=user.created_at.isoformat(), id=user.id)


def assert_utc(value: datetime | None) -> None:
    assert value is not None and value.utcoffset() == timedelta(0)


NEW_USER_HASH = "argon2-hash"


async def new_user(
    store: IamStore, username: str, *, display_name: str | None = None, email: str | None = None
) -> UserRecord:
    data = NewUser(
        username=username,
        display_name=display_name or username,
        password_hash=NEW_USER_HASH,
        email=email,
    )
    return await store.create_user(data)


async def new_users(store: IamStore, prefix: str, count: int) -> list[UserRecord]:
    return [await new_user(store, f"{prefix}{n}") for n in range(1, count + 1)]


async def new_group(
    store: IamStore, name: str, parent_id: str | None = None, sort_order: int = 0
) -> GroupRecord:
    return await store.create_group(NewGroup(name=name, parent_id=parent_id, sort_order=sort_order))


async def new_role(store: IamStore, name: str, *codes: str) -> RoleRecord:
    return await store.create_role(NewRole(name=name, description="", permissions=frozenset(codes)))


async def bind(store: IamStore, role_id: str, subject: Subject, minutes: int = 0) -> bool:
    return await store.add_role_binding(BindingRecord(role_id, subject, None, at(minutes)))


async def user_ids_matching(store: IamStore, **filters: Any) -> list[str]:
    return ids((await store.list_users(UserFilter(**filters), ALL)).items)


async def must_get(store: IamStore, user_id: str) -> UserRecord:
    user = await store.get_user(user_id)
    assert user is not None
    return user


async def reserve(
    store: IamStore,
    user_id: str,
    now: datetime = T0,
    *,
    locked_until: datetime = LOCKED_UNTIL,
    max_failures: int = MAX_FAILURES,
) -> LoginReserved | LoginLocked | None:
    return await store.reserve_login_attempt(
        user_id, max_failures=max_failures, now=now, locked_until=locked_until
    )


def reserved(
    attempt: int,
    *,
    locks: bool,
    password_hash: str = NEW_USER_HASH,
    status: UserStatus = UserStatus.ACTIVE,
) -> LoginReserved:
    """占到名额的期望结果；哈希、状态默认是 new_user 建出来的值。"""
    return LoginReserved(attempt, locks=locks, password_hash=password_hash, status=status)


# ---------------------------------------------------------------- 用户


@contract
async def create_user_fills_defaults(h: StoreHarness) -> None:
    user = await h.store.create_user(
        NewUser(
            username="alice",
            display_name="Alice",
            password_hash="h1",
            email="a@example.com",
            created_by="usr_admin",
        )
    )
    assert user.id.startswith("usr_")
    assert (user.username, user.display_name, user.email) == ("alice", "Alice", "a@example.com")
    assert user.status == UserStatus.ACTIVE and isinstance(user.status, UserStatus)
    assert user.is_active and user.must_change_password and user.password_hash == "h1"
    assert (user.failed_login_count, user.source) == (0, "local")
    assert user.locked_until is None and user.last_login_at is None and user.deleted_at is None
    assert_utc(user.created_at)
    assert_utc(user.updated_at)
    assert await h.store.get_user(user.id) == user
    assert await h.store.get_user_by_username("alice") == user
    assert await h.store.get_user("usr_missing") is None
    assert await h.store.get_user_by_username("nobody") is None


@contract
async def duplicate_username_keeps_store_usable(h: StoreHarness) -> None:
    first = await new_user(h.store, "alice")
    with pytest.raises(DuplicateError) as caught:
        await new_user(h.store, "alice", display_name="冒名")
    assert caught.value.field == "username"
    second = await new_user(h.store, "bob")
    assert ids(await h.store.list_users_by_ids([first.id, second.id])) == [second.id, first.id]
    assert (await h.store.list_users(UserFilter(), ALL)).total == 2
    assert (await must_get(h.store, first.id)).display_name == "alice"


@contract
async def soft_delete_hides_user_and_frees_username(h: StoreHarness) -> None:
    user = await new_user(h.store, "alice")
    deleted_at = datetime(2026, 12, 20, 9, 30, tzinfo=UTC)
    assert await h.store.soft_delete_user(user.id, deleted_at) is True
    assert await h.store.soft_delete_user(user.id, deleted_at) is False
    assert await h.store.soft_delete_user("usr_missing", deleted_at) is False
    assert await h.store.get_user(user.id) is None
    assert await h.store.get_user_by_username("alice") is None
    assert await h.store.list_users_by_ids([user.id]) == []
    [history] = await h.store.list_users_by_ids([user.id], include_deleted=True)
    assert history.deleted_at == deleted_at and not history.is_active
    assert await h.store.update_user(user.id, {"display_name": "改名"}) is None
    assert (await h.store.list_users(UserFilter(), ALL)).total == 0
    assert await h.store.search_users("alice", 10) == []
    again = await new_user(h.store, "alice")
    assert again.id != user.id


@contract
async def update_user_applies_patch(h: StoreHarness) -> None:
    user = await new_user(h.store, "alice")
    login, locked = at(60), at(90)
    updated = await h.store.update_user(
        user.id,
        {
            "display_name": "爱丽丝",
            "email": "alice@corp.cn",
            "status": UserStatus.DISABLED,
            "password_hash": "h2",
            "must_change_password": False,
            "password_changed_at": login,
            "failed_login_count": 3,
            "locked_until": locked,
            "last_login_at": login,
            "last_login_ip": "10.0.0.1",
        },
    )
    assert updated is not None
    assert (updated.display_name, updated.email, updated.password_hash) == (
        "爱丽丝",
        "alice@corp.cn",
        "h2",
    )
    assert updated.status == UserStatus.DISABLED and not updated.is_active
    assert not updated.must_change_password and updated.failed_login_count == 3
    assert updated.locked_until == locked and updated.is_locked(login)
    assert (updated.last_login_at, updated.last_login_ip) == (login, "10.0.0.1")
    assert updated.created_at == user.created_at and updated.updated_at >= user.updated_at
    assert await h.store.get_user(user.id) == updated
    cleared = await h.store.update_user(
        user.id, {"locked_until": None, "email": None, "failed_login_count": 0}
    )
    assert cleared is not None and cleared.locked_until is None and cleared.email is None
    assert await h.store.update_user(user.id, {}) == cleared
    assert await h.store.update_user("usr_missing", {"display_name": "x"}) is None
    with pytest.raises(ValueError):
        await h.store.update_user(user.id, cast(UserPatch, {"username": "mallory"}))
    assert (await must_get(h.store, user.id)).username == "alice"


@contract
async def reserve_login_attempt_counts_then_locks(h: StoreHarness) -> None:
    user = await new_user(h.store, "alice")
    # 传入东八区时间：按 UTC 保存，读回是同一时刻
    until = LOCKED_UNTIL.astimezone(timezone(timedelta(hours=8)))
    assert await reserve(h.store, user.id, locked_until=until) == reserved(1, locks=False)
    assert (await must_get(h.store, user.id)).failed_login_count == 1
    assert await reserve(h.store, user.id, locked_until=until) == reserved(2, locks=False)
    second = await must_get(h.store, user.id)
    assert (second.failed_login_count, second.locked_until) == (2, None)
    assert await reserve(h.store, user.id, locked_until=until) == reserved(3, locks=True)
    locked = await must_get(h.store, user.id)
    assert (locked.failed_login_count, locked.locked_until) == (0, until)
    assert_utc(locked.locked_until)


@contract
async def reserve_login_attempt_refuses_while_locked(h: StoreHarness) -> None:
    user = await new_user(h.store, "alice")
    await h.store.update_user(user.id, {"failed_login_count": MAX_FAILURES - 1})
    assert await reserve(h.store, user.id) == reserved(MAX_FAILURES, locks=True)
    locked = await must_get(h.store, user.id)
    # 锁定期内没有名额、什么都不改（含 updated_at）：上限调成 1 也不会再锁一次
    assert await reserve(h.store, user.id, at(14), max_failures=1) == LoginLocked()
    assert await must_get(h.store, user.id) == locked
    # 到点（locked_until 等于 now）即解锁，与 UserRecord.is_locked 一致；从 1 重新计
    assert await reserve(h.store, user.id, LOCKED_UNTIL) == reserved(1, locks=False)
    again = await must_get(h.store, user.id)
    assert (again.failed_login_count, again.locked_until) == (1, LOCKED_UNTIL)


@contract
async def reserve_login_attempt_after_unlock_starts_from_one(h: StoreHarness) -> None:
    """后台解锁、命令行重置密码都是计数清零、锁定置空：之后马上能占名额，从 1 计。"""
    user = await new_user(h.store, "alice")
    await h.store.update_user(user.id, {"failed_login_count": MAX_FAILURES - 1})
    assert await reserve(h.store, user.id) == reserved(MAX_FAILURES, locks=True)
    await h.store.update_user(user.id, {"failed_login_count": 0, "locked_until": None})
    assert await reserve(h.store, user.id) == reserved(1, locks=False)


@contract
async def reserve_login_attempt_reports_the_count_that_locked(h: StoreHarness) -> None:
    """上限调低后存量计数可能已超过上限：下一次即锁定，返回的是触发锁定的真实次数。"""
    user = await new_user(h.store, "alice")
    await h.store.update_user(user.id, {"failed_login_count": 5})
    assert await reserve(h.store, user.id) == reserved(6, locks=True)
    assert (await must_get(h.store, user.id)).failed_login_count == 0


@contract
async def reserve_login_attempt_returns_the_current_hash_and_status(h: StoreHarness) -> None:
    """登录用占名额返回的哈希和状态校验密码、判断停用：必须是这一行此刻的值，不是建号时的。"""
    user = await new_user(h.store, "alice")
    await h.store.update_user(user.id, {"password_hash": "argon2-new"})
    assert await reserve(h.store, user.id) == reserved(1, locks=False, password_hash="argon2-new")
    await h.store.update_user(user.id, {"status": UserStatus.DISABLED})
    assert await reserve(h.store, user.id) == reserved(
        2, locks=False, password_hash="argon2-new", status=UserStatus.DISABLED
    )
    reserved_row = await must_get(h.store, user.id)
    assert (reserved_row.password_hash, reserved_row.status) == ("argon2-new", UserStatus.DISABLED)


@contract
async def reserve_login_attempt_skips_missing_and_deleted_users(h: StoreHarness) -> None:
    gone = await new_user(h.store, "gone")
    await h.store.soft_delete_user(gone.id, at(0))
    [before] = await h.store.list_users_by_ids([gone.id], include_deleted=True)
    assert await reserve(h.store, "usr_missing") is None
    # 上限 1：要是误改了已删除的行，会走锁定分支、连 locked_until 一起改掉
    assert await reserve(h.store, gone.id, max_failures=1) is None
    assert await h.store.list_users_by_ids([gone.id], include_deleted=True) == [before]


@contract
async def reserve_login_attempt_changes_only_counters(h: StoreHarness) -> None:
    user = await new_user(h.store, "alice", email="alice@corp.cn")
    # 停用账号照样占名额：停用只在密码正确之后才暴露
    before = await h.store.update_user(
        user.id,
        {"status": UserStatus.DISABLED, "last_login_at": at(1), "last_login_ip": "10.0.0.1"},
    )
    assert before is not None
    disabled = UserStatus.DISABLED
    assert await reserve(h.store, user.id) == reserved(1, locks=False, status=disabled)
    counted = await must_get(h.store, user.id)
    assert counted == replace(before, failed_login_count=1, updated_at=counted.updated_at)
    assert counted.updated_at >= before.updated_at
    assert await reserve(h.store, user.id) == reserved(2, locks=False, status=disabled)
    assert await reserve(h.store, user.id) == reserved(3, locks=True, status=disabled)
    locked = await must_get(h.store, user.id)
    assert locked == replace(before, locked_until=LOCKED_UNTIL, updated_at=locked.updated_at)
    assert locked.updated_at >= counted.updated_at


@contract
async def list_users_by_ids_dedupes_and_skips_unknown(h: StoreHarness) -> None:
    alice = await new_user(h.store, "alice")
    bob = await new_user(h.store, "bob")
    assert await h.store.list_users_by_ids([]) == []
    found = await h.store.list_users_by_ids([alice.id, "usr_missing", alice.id, bob.id])
    assert ids(found) == [bob.id, alice.id]


@contract
async def list_users_by_ids_keeps_disabled_and_drops_deleted(h: StoreHarness) -> None:
    """批量查姓名（knowledge-admin-v2.md 第 2.5 节）：停用的照样返回，已删除的默认不返回。"""
    alice = await new_user(h.store, "alice")
    bob = await new_user(h.store, "bob")
    gone = await new_user(h.store, "gone")
    await h.store.update_user(bob.id, {"status": UserStatus.DISABLED})
    await h.store.soft_delete_user(gone.id, T0)
    found = await h.store.list_users_by_ids([alice.id, bob.id, gone.id])
    assert ids(found) == [bob.id, alice.id]
    by_id = {user.id: user for user in found}
    assert by_id[bob.id].status == UserStatus.DISABLED
    assert by_id[alice.id].status == UserStatus.ACTIVE


@contract
async def list_users_pages_newest_first(h: StoreHarness) -> None:
    created = await new_users(h.store, "user", 5)
    seen: list[str] = []
    has_more: list[bool] = []
    cursor: CursorPayload | None = None
    while not has_more or has_more[-1]:
        page = await h.store.list_users(UserFilter(), PageRequest(limit=2, after=cursor))
        assert (page.total, page.total_capped) == (5, False)
        seen += ids(page.items)
        has_more.append(page.has_more)
        cursor = cursor_after(page.items[-1])
    assert seen == ids(reversed(created))
    assert has_more == [True, True, False]
    exact = await h.store.list_users(UserFilter(), PageRequest(limit=5))
    assert len(exact.items) == 5 and not exact.has_more


@contract
async def list_users_total_is_capped(h: StoreHarness) -> None:
    await new_users(h.store, "user", 4)
    exact = await h.capped(4).list_users(UserFilter(), PageRequest(limit=2))
    assert (exact.total, exact.total_capped, len(exact.items), exact.has_more) == (
        4,
        False,
        2,
        True,
    )
    over = await h.capped(3).list_users(UserFilter(), ALL)
    assert (over.total, over.total_capped, len(over.items)) == (3, True, 4)


@contract
async def list_users_rejects_malformed_cursor(h: StoreHarness) -> None:
    await new_user(h.store, "alice")
    bad = PageRequest(limit=2, after=CursorPayload(sort_value="not-a-time", id="usr_x"))
    with pytest.raises(AppError) as caught:
        await h.store.list_users(UserFilter(), bad)
    assert caught.value.code == "INVALID_CURSOR"


@contract
async def list_users_filters_by_text_and_status(h: StoreHarness) -> None:
    alice = await new_user(h.store, "alice", display_name="Alice Wang", email="alice@example.com")
    bob = await new_user(h.store, "bob_2", display_name="鲍勃")
    carol = await new_user(h.store, "carol", display_name="100% Carol", email="c@corp.cn")
    await h.store.update_user(bob.id, {"status": UserStatus.DISABLED})
    assert await user_ids_matching(h.store, q="ALICE") == [alice.id]
    assert await user_ids_matching(h.store, q="EXAMPLE.com") == [alice.id]
    assert await user_ids_matching(h.store, q="鲍") == [bob.id]
    assert await user_ids_matching(h.store, q="_") == [bob.id]
    assert await user_ids_matching(h.store, q="%") == [carol.id]
    assert await user_ids_matching(h.store, q="\\") == []
    assert await user_ids_matching(h.store, q="  ") == [carol.id, bob.id, alice.id]
    assert await user_ids_matching(h.store, status=UserStatus.DISABLED) == [bob.id]
    assert await user_ids_matching(h.store, status=UserStatus.ACTIVE, q="c") == [
        carol.id,
        alice.id,
    ]


@contract
async def list_users_filters_by_group_and_role(h: StoreHarness) -> None:
    root = await new_group(h.store, "总部")
    dept = await new_group(h.store, "研发", root.id)
    team = await new_group(h.store, "平台", dept.id)
    u1, u2, u3, u4, u5 = await new_users(h.store, "member", 5)
    await h.store.add_group_members(root.id, [u1.id])
    await h.store.add_group_members(dept.id, [u2.id, u4.id])
    await h.store.add_group_members(team.id, [u3.id, u4.id])
    assert await user_ids_matching(h.store, group_id=root.id) == [u1.id]
    tree = await h.store.list_users(UserFilter(group_id=root.id, include_descendants=True), ALL)
    assert ids(tree.items) == [u4.id, u3.id, u2.id, u1.id] and tree.total == 4
    assert await user_ids_matching(h.store, group_id=dept.id, include_descendants=True) == [
        u4.id,
        u3.id,
        u2.id,
    ]
    assert await user_ids_matching(h.store, group_id="grp_missing", include_descendants=True) == []
    await bind(h.store, "role_builder", user_of(u5.id))
    await bind(h.store, "role_builder", group_of(dept.id))
    assert await user_ids_matching(h.store, role_id="role_builder") == [u5.id]
    assert await user_ids_matching(h.store, role_id="role_builder", group_id=dept.id) == []


@contract
async def list_group_members_direct_tree_and_pages(h: StoreHarness) -> None:
    dept = await new_group(h.store, "研发")
    team = await new_group(h.store, "平台", dept.id)
    a, b, c = await new_users(h.store, "member", 3)
    await h.store.add_group_members(dept.id, [a.id])
    await h.store.add_group_members(team.id, [a.id, b.id, c.id])
    await h.store.soft_delete_user(c.id, at(0))
    direct = await h.store.list_group_members(dept.id, include_descendants=False, q=None, page=ALL)
    assert ids(direct.items) == [a.id] and direct.total == 1
    first = await h.store.list_group_members(
        dept.id, include_descendants=True, q=None, page=PageRequest(limit=1)
    )
    assert ids(first.items) == [b.id] and first.has_more and first.total == 2
    rest = await h.store.list_group_members(
        dept.id,
        include_descendants=True,
        q=None,
        page=PageRequest(limit=1, after=cursor_after(first.items[0])),
    )
    assert ids(rest.items) == [a.id] and not rest.has_more and rest.total == 2
    found = await h.store.list_group_members(dept.id, include_descendants=True, q="R1", page=ALL)
    assert ids(found.items) == [a.id]


@contract
async def list_group_members_search_skips_email(h: StoreHarness) -> None:
    """成员结果不含邮箱，搜索也不按邮箱匹配；按用户名、姓名照常能搜到。"""
    dept = await new_group(h.store, "总办")
    ceo = await new_user(h.store, "boss", display_name="王总", email="ceo.2026@corp.cn")
    await h.store.add_group_members(dept.id, [ceo.id])

    async def found(q: str) -> list[str]:
        page = await h.store.list_group_members(dept.id, include_descendants=False, q=q, page=ALL)
        return ids(page.items)

    assert await found("ceo.2026") == []
    assert await found("corp.cn") == []
    assert await found("BOSS") == [ceo.id]
    assert await found("王") == [ceo.id]


@contract
async def search_users_returns_active_matches(h: StoreHarness) -> None:
    zed = await new_user(h.store, "zed", display_name="Zed 张")
    amy = await new_user(h.store, "amy", display_name="张艾米")
    off = await new_user(h.store, "zhang_off", display_name="张停用")
    gone = await new_user(h.store, "zhang_gone", display_name="张已删")
    await h.store.update_user(off.id, {"status": UserStatus.DISABLED})
    await h.store.soft_delete_user(gone.id, at(0))
    assert ids(await h.store.search_users("张", 10)) == [amy.id, zed.id]
    assert ids(await h.store.search_users("张", 1)) == [amy.id]
    assert ids(await h.store.search_users(" ZED ", 10)) == [zed.id]
    assert await h.store.search_users("张", 0) == []
    assert await h.store.search_users("   ", 10) == []


@contract
async def search_users_ignores_email(h: StoreHarness) -> None:
    """选人结果不含邮箱，所以也不按邮箱匹配；按邮箱筛选只在用户列表里（要 iam.user.read）。"""
    bob = await new_user(h.store, "bob", display_name="鲍勃", email="secret.mailbox@corp.cn")
    assert await h.store.search_users("secret", 10) == []
    assert await h.store.search_users("corp.cn", 10) == []
    assert ids(await h.store.search_users("bo", 10)) == [bob.id]
    assert ids(await h.store.search_users("鲍", 10)) == [bob.id]
    assert await user_ids_matching(h.store, q="secret") == [bob.id]


# ---------------------------------------------------------------- 部门


@contract
async def groups_create_get_and_order(h: StoreHarness) -> None:
    b = await new_group(h.store, "B部", sort_order=1)
    a = await new_group(h.store, "A部", sort_order=1)
    z = await new_group(h.store, "Z部", sort_order=0)
    child = await new_group(h.store, "A部", b.id)
    assert child.id.startswith("grp_") and child.parent_id == b.id and child.sort_order == 0
    assert child.source == "local"
    assert_utc(child.created_at)
    assert_utc(child.updated_at)
    assert ids(await h.store.list_groups()) == [child.id, z.id, a.id, b.id]
    assert await h.store.get_group(child.id) == child
    assert await h.store.get_group("grp_missing") is None
    assert ids(await h.store.list_groups_by_ids([b.id, "grp_missing", b.id, a.id])) == [
        a.id,
        b.id,
    ]
    assert await h.store.list_groups_by_ids([]) == []


@contract
async def duplicate_group_name_among_siblings(h: StoreHarness) -> None:
    root = await new_group(h.store, "总部")
    with pytest.raises(DuplicateError) as top:
        await new_group(h.store, "总部")
    assert top.value.field == "group_name"
    dept = await new_group(h.store, "研发", root.id)
    with pytest.raises(DuplicateError) as nested:
        await new_group(h.store, "研发", root.id)
    assert nested.value.field == "group_name"
    elsewhere = await new_group(h.store, "研发")
    assert elsewhere.parent_id is None
    assert await h.store.list_descendant_group_ids(root.id) == {root.id, dept.id}
    assert len(await h.store.list_groups()) == 3


@contract
async def group_tree_closure_includes_self(h: StoreHarness) -> None:
    chain = [await new_group(h.store, "一级")]
    for name in ("二级", "三级", "四级"):
        chain.append(await new_group(h.store, name, chain[-1].id))
    other = await new_group(h.store, "其他")
    root, leaf = chain[0], chain[-1]
    descendants = await h.store.list_descendant_group_ids(root.id)
    assert isinstance(descendants, frozenset) and descendants == set(ids(chain))
    assert await h.store.list_descendant_group_ids(leaf.id) == {leaf.id}
    assert await h.store.list_descendant_group_ids("grp_missing") == frozenset()
    assert await h.store.list_ancestor_group_ids([leaf.id]) == set(ids(chain))
    assert await h.store.list_ancestor_group_ids([chain[1].id, other.id, "grp_missing"]) == {
        root.id,
        chain[1].id,
        other.id,
    }
    assert await h.store.list_ancestor_group_ids([]) == frozenset()
    assert await h.store.count_child_groups(root.id) == 1
    assert await h.store.count_child_groups(leaf.id) == 0


@contract
async def update_group_renames_within_siblings(h: StoreHarness) -> None:
    root = await new_group(h.store, "总部")
    a = await new_group(h.store, "甲", root.id)
    b = await new_group(h.store, "乙", root.id)
    renamed = await h.store.update_group(a.id, {"name": "丙", "sort_order": 5})
    assert renamed is not None and (renamed.name, renamed.sort_order) == ("丙", 5)
    assert renamed.parent_id == root.id and renamed.updated_at >= a.updated_at
    with pytest.raises(DuplicateError) as caught:
        await h.store.update_group(b.id, {"name": "丙"})
    assert caught.value.field == "group_name"
    assert await h.store.get_group(b.id) == b
    assert await h.store.update_group(b.id, {"name": "乙"}) is not None
    assert await h.store.update_group(b.id, {}) == await h.store.get_group(b.id)
    assert await h.store.update_group("grp_missing", {"name": "丁"}) is None


@contract
async def move_group_rebuilds_subtree_paths(h: StoreHarness) -> None:
    a = await new_group(h.store, "甲")
    a1 = await new_group(h.store, "甲一", a.id)
    a2 = await new_group(h.store, "甲二", a1.id)
    b = await new_group(h.store, "乙")
    moved = await h.store.move_group(a1.id, b.id)
    assert moved is not None and moved.parent_id == b.id and moved.updated_at >= a1.updated_at
    assert await h.store.list_descendant_group_ids(b.id) == {b.id, a1.id, a2.id}
    assert await h.store.list_descendant_group_ids(a.id) == {a.id}
    assert await h.store.list_ancestor_group_ids([a2.id]) == {a2.id, a1.id, b.id}
    top = await h.store.move_group(a1.id, None)
    assert top is not None and top.parent_id is None
    assert await h.store.list_ancestor_group_ids([a2.id]) == {a2.id, a1.id}
    assert await h.store.list_descendant_group_ids(b.id) == {b.id}
    assert await h.store.move_group(a1.id, None) == top
    back = await h.store.move_group(a1.id, a.id)
    assert back is not None and back.parent_id == a.id
    assert await h.store.list_ancestor_group_ids([a2.id]) == {a2.id, a1.id, a.id}
    assert await h.store.move_group("grp_missing", b.id) is None


@contract
async def move_group_name_conflict_changes_nothing(h: StoreHarness) -> None:
    a = await new_group(h.store, "甲")
    b = await new_group(h.store, "乙")
    under_a = await new_group(h.store, "同名", a.id)
    under_b = await new_group(h.store, "同名", b.id)
    leaf = await new_group(h.store, "叶", under_a.id)
    with pytest.raises(DuplicateError) as caught:
        await h.store.move_group(under_a.id, b.id)
    assert caught.value.field == "group_name"
    assert await h.store.get_group(under_a.id) == under_a
    assert await h.store.list_ancestor_group_ids([leaf.id]) == {leaf.id, under_a.id, a.id}
    assert await h.store.list_descendant_group_ids(b.id) == {b.id, under_b.id}


@contract
async def delete_group_removes_paths(h: StoreHarness) -> None:
    root = await new_group(h.store, "总部")
    dept = await new_group(h.store, "研发", root.id)
    assert await h.store.delete_group(dept.id) is True
    assert await h.store.delete_group(dept.id) is False
    assert await h.store.get_group(dept.id) is None
    assert await h.store.list_descendant_group_ids(root.id) == {root.id}
    assert await h.store.count_child_groups(root.id) == 0
    assert ids(await h.store.list_groups()) == [root.id]


@contract
async def group_members_add_remove_and_count(h: StoreHarness) -> None:
    dept = await new_group(h.store, "研发")
    empty = await new_group(h.store, "空部门")
    a, b, gone, late = await new_users(h.store, "member", 4)
    await h.store.soft_delete_user(gone.id, at(0))
    assert await h.store.add_group_members(dept.id, [a.id, b.id, a.id]) == 2
    assert await h.store.add_group_members(dept.id, [a.id, gone.id, "usr_missing"]) == 0
    assert await h.store.add_group_members("grp_missing", [a.id]) == 0
    assert await h.store.add_group_members(dept.id, []) == 0
    assert await h.store.add_group_members(dept.id, [late.id]) == 1
    await h.store.soft_delete_user(late.id, at(1))
    assert await h.store.list_user_group_ids(a.id) == {dept.id}
    assert await h.store.count_members_by_group() == {dept.id: 2, empty.id: 0}
    assert await h.store.remove_group_member(dept.id, b.id) is True
    assert await h.store.remove_group_member(dept.id, b.id) is False
    assert await h.store.list_user_group_ids(b.id) == frozenset()


@contract
async def user_groups_replace_and_batch_list(h: StoreHarness) -> None:
    g1 = await new_group(h.store, "甲", sort_order=1)
    g2 = await new_group(h.store, "乙", sort_order=0)
    g3 = await new_group(h.store, "丙", sort_order=2)
    u, v, gone = await new_users(h.store, "member", 3)
    await h.store.set_user_groups(u.id, [g1.id, g2.id, "grp_missing"])
    assert await h.store.list_user_group_ids(u.id) == {g1.id, g2.id}
    by_user = await h.store.list_groups_for_users([u.id, v.id, u.id])
    assert {key: ids(groups) for key, groups in by_user.items()} == {u.id: [g2.id, g1.id], v.id: []}
    await h.store.set_user_groups(u.id, [g3.id, g1.id])
    assert await h.store.list_user_group_ids(u.id) == {g1.id, g3.id}
    await h.store.set_user_groups(u.id, [])
    assert await h.store.list_user_group_ids(u.id) == frozenset()
    await h.store.soft_delete_user(gone.id, at(0))
    await h.store.set_user_groups(gone.id, [g1.id])
    assert await h.store.list_user_group_ids(gone.id) == frozenset()
    await h.store.add_group_members(g1.id, [u.id])
    await h.store.add_group_members(g2.id, [u.id])
    assert await h.store.remove_user_from_all_groups(u.id) == 2
    assert await h.store.remove_user_from_all_groups(u.id) == 0
    assert await h.store.list_groups_for_users([]) == {}


@contract
async def search_groups_matches_name(h: StoreHarness) -> None:
    platform = await new_group(h.store, "Platform 平台", sort_order=1)
    ops = await new_group(h.store, "平台运维", sort_order=0)
    odd = await new_group(h.store, "100%_测试")
    assert ids(await h.store.search_groups("平台", 10)) == [ops.id, platform.id]
    assert ids(await h.store.search_groups("平台", 1)) == [ops.id]
    assert ids(await h.store.search_groups("PLATFORM", 10)) == [platform.id]
    assert ids(await h.store.search_groups("%_", 10)) == [odd.id]
    assert await h.store.search_groups("", 10) == []
    assert await h.store.search_groups("平台", 0) == []


# ---------------------------------------------------------------- 角色


@contract
async def default_roles_are_seeded(h: StoreHarness) -> None:
    roles = await h.store.list_roles()
    assert roles[0].id == SUPER_ADMIN_ROLE_ID and roles[0].is_system
    assert roles[0].permissions == frozenset()
    assert [role.is_system for role in roles] == [True] + [False] * (len(DEFAULT_ROLES) - 1)
    assert {role.id: role.permissions for role in roles} == {
        seed.id: seed.permissions for seed in DEFAULT_ROLES
    }
    assert all(isinstance(role.permissions, frozenset) for role in roles)
    super_admin = await h.store.get_role(SUPER_ADMIN_ROLE_ID)
    assert super_admin is not None and super_admin.name == "超级管理员"


@contract
async def create_role_and_reject_duplicate_name(h: StoreHarness) -> None:
    codes = frozenset({"iam.user.read", "audit.log.read"})
    role = await h.store.create_role(
        NewRole(name="运营", description="日常运营", permissions=codes, created_by="usr_admin")
    )
    assert role.id.startswith("role_") and not role.is_system
    assert (role.name, role.description, role.permissions) == ("运营", "日常运营", codes)
    assert_utc(role.created_at)
    assert await h.store.get_role(role.id) == role
    assert (await h.store.list_roles())[-1] == role
    with pytest.raises(DuplicateError) as caught:
        await new_role(h.store, "管理员", "iam.user.read")
    assert caught.value.field == "role_name"
    assert len(await h.store.list_roles()) == len(DEFAULT_ROLES) + 1
    empty = await new_role(h.store, "空角色")
    assert empty.permissions == frozenset()
    fetched = await h.store.get_role(empty.id)
    assert fetched is not None and fetched.permissions == frozenset()
    assert await h.store.get_role("role_missing") is None


@contract
async def update_role_replaces_permissions(h: StoreHarness) -> None:
    role = await new_role(h.store, "运营", "iam.user.read", "audit.log.read")
    renamed = await h.store.update_role(role.id, {"name": "运营二组", "description": "新说明"})
    assert renamed is not None and renamed.permissions == role.permissions
    assert (renamed.name, renamed.description) == ("运营二组", "新说明")
    replaced = await h.store.update_role(role.id, {"permissions": frozenset({"model.read"})})
    assert replaced is not None and replaced.permissions == {"model.read"}
    assert replaced.name == "运营二组" and replaced.updated_at >= renamed.updated_at
    assert await h.store.get_role(role.id) == replaced
    with pytest.raises(DuplicateError) as caught:
        await h.store.update_role(
            role.id, {"name": "审计员", "permissions": frozenset({"tool.read"})}
        )
    assert caught.value.field == "role_name"
    assert await h.store.get_role(role.id) == replaced
    cleared = await h.store.update_role(role.id, {"permissions": frozenset()})
    assert cleared is not None and cleared.permissions == frozenset()
    assert await h.store.update_role(role.id, {}) == await h.store.get_role(role.id)
    assert await h.store.update_role("role_missing", {"name": "x"}) is None
    missing = await h.store.update_role("role_missing", {"permissions": frozenset({"tool.read"})})
    assert missing is None


@contract
async def delete_role_cascades_bindings(h: StoreHarness) -> None:
    role = await new_role(h.store, "运营", "iam.user.read")
    user = await new_user(h.store, "alice")
    await bind(h.store, role.id, user_of(user.id))
    assert await h.store.delete_role(role.id) is True
    assert await h.store.delete_role(role.id) is False
    assert await h.store.get_role(role.id) is None
    assert await h.store.list_role_bindings(role.id) == []
    assert role.id not in await h.store.count_bindings_by_role()
    assert await h.store.list_user_roles([user.id]) == {user.id: []}


@contract
async def list_roles_by_ids_orders_system_first(h: StoreHarness) -> None:
    custom = await new_role(h.store, "运营")
    found = await h.store.list_roles_by_ids(
        [custom.id, "role_missing", "role_admin", SUPER_ADMIN_ROLE_ID, custom.id]
    )
    assert ids(found) == [SUPER_ADMIN_ROLE_ID, "role_admin", custom.id]
    assert await h.store.list_roles_by_ids([]) == []


@contract
async def role_bindings_add_list_count_remove(h: StoreHarness) -> None:
    role = await new_role(h.store, "运营", "iam.directory.read")
    other = await new_role(h.store, "访客", "model.read")
    user = await new_user(h.store, "alice")
    group = await new_group(h.store, "研发")
    first = BindingRecord(role.id, user_of(user.id), granted_by="usr_admin", granted_at=at(1))
    second = BindingRecord(role.id, group_of(group.id), granted_by=None, granted_at=at(2))
    assert await h.store.add_role_binding(first) is True
    assert await h.store.add_role_binding(replace(first, granted_at=at(9))) is False
    assert await h.store.add_role_binding(second) is True
    assert await bind(h.store, other.id, user_of(user.id), minutes=3) is True
    bindings = await h.store.list_role_bindings(role.id)
    assert bindings == [first, second]
    assert isinstance(bindings[0].subject.type, SubjectType)
    counts = await h.store.count_bindings_by_role()
    assert counts[role.id] == BindingCounts(users=1, groups=1)
    assert counts["role_admin"] == BindingCounts(users=0, groups=0)
    assert set(counts) == set(ids(await h.store.list_roles()))
    assert await h.store.remove_role_binding(role.id, group_of(group.id)) is True
    assert await h.store.remove_role_binding(role.id, group_of(group.id)) is False
    assert await h.store.delete_subject_bindings(user_of(user.id)) == 2
    assert await h.store.list_role_bindings(role.id) == []
    assert await h.store.delete_subject_bindings(user_of(user.id)) == 0


@contract
async def role_binding_rejects_invalid_subjects(h: StoreHarness) -> None:
    group = await new_group(h.store, "研发")
    role = await new_role(h.store, "运营")
    with pytest.raises(ValueError):
        await bind(h.store, SUPER_ADMIN_ROLE_ID, group_of(group.id))
    with pytest.raises(ValueError):
        await bind(h.store, role.id, EVERYONE)
    assert await h.store.list_role_bindings(SUPER_ADMIN_ROLE_ID) == []
    assert await bind(h.store, role.id, group_of(group.id)) is True


@contract
async def role_bindings_batch_add_and_remove(h: StoreHarness) -> None:
    first = await new_role(h.store, "甲角色")
    second = await new_role(h.store, "乙角色")
    u, v = await new_users(h.store, "member", 2)
    group = await new_group(h.store, "研发")
    assert await h.store.add_role_bindings([]) == 0
    added = await h.store.add_role_bindings(
        [
            BindingRecord(first.id, user_of(u.id), "usr_admin", at(1)),
            BindingRecord(second.id, user_of(u.id), None, at(2)),
            BindingRecord(first.id, user_of(u.id), None, at(3)),
            BindingRecord(first.id, user_of(v.id), None, at(4)),
            BindingRecord(first.id, group_of(group.id), None, at(5)),
        ]
    )
    assert added == 4
    again = [
        BindingRecord(first.id, user_of(u.id), None, at(6)),
        BindingRecord("role_auditor", user_of(u.id), None, at(7)),
    ]
    assert await h.store.add_role_bindings(again) == 1
    bindings = await h.store.list_role_bindings(first.id)
    assert [(b.subject, b.granted_by, b.granted_at) for b in bindings] == [
        (user_of(u.id), "usr_admin", at(1)),
        (user_of(v.id), None, at(4)),
        (group_of(group.id), None, at(5)),
    ]
    assert await h.store.remove_role_bindings(user_of(u.id), []) == 0
    removed = await h.store.remove_role_bindings(
        user_of(u.id), [first.id, second.id, "role_missing", first.id]
    )
    assert removed == 2
    roles_by_user = await h.store.list_user_roles([u.id, v.id])
    assert {key: ids(roles) for key, roles in roles_by_user.items()} == {
        u.id: ["role_auditor"],
        v.id: [first.id],
    }
    assert ids(await h.store.list_roles_for_subjects([group_of(group.id)])) == [first.id]
    assert await h.store.remove_role_bindings(user_of(u.id), [first.id]) == 0


@contract
async def role_bindings_batch_rejects_invalid_as_a_whole(h: StoreHarness) -> None:
    role = await new_role(h.store, "运营")
    (user,) = await new_users(h.store, "member", 1)
    group = await new_group(h.store, "研发")
    valid = BindingRecord(role.id, user_of(user.id), None, at(1))
    for invalid in (
        BindingRecord(SUPER_ADMIN_ROLE_ID, group_of(group.id), None, at(2)),
        BindingRecord(role.id, EVERYONE, None, at(2)),
    ):
        with pytest.raises(ValueError):
            await h.store.add_role_bindings([valid, invalid])
    assert await h.store.list_role_bindings(role.id) == []
    assert await h.store.list_role_bindings(SUPER_ADMIN_ROLE_ID) == []
    admin = BindingRecord(SUPER_ADMIN_ROLE_ID, user_of(user.id), None, at(3))
    assert await h.store.add_role_bindings([valid, admin]) == 2
    assert await h.store.count_active_super_admins() == 1


@contract
async def roles_for_subjects_and_users(h: StoreHarness) -> None:
    first = await new_role(h.store, "甲角色", "iam.user.read")
    second = await new_role(h.store, "乙角色", "model.read")
    u, v = await new_users(h.store, "member", 2)
    group = await new_group(h.store, "研发")
    await bind(h.store, first.id, user_of(u.id))
    await bind(h.store, first.id, group_of(group.id))
    await bind(h.store, second.id, group_of(group.id))
    found = await h.store.list_roles_for_subjects([user_of(u.id), group_of(group.id)])
    assert ids(found) == [first.id, second.id]
    assert found[0].permissions == {"iam.user.read"}
    assert await h.store.list_roles_for_subjects([]) == []
    assert await h.store.list_roles_for_subjects([group_of("grp_missing"), EVERYONE]) == []
    by_user = await h.store.list_user_roles([u.id, v.id, u.id])
    assert {key: ids(roles) for key, roles in by_user.items()} == {u.id: [first.id], v.id: []}
    assert by_user[u.id][0].permissions == {"iam.user.read"}
    assert await h.store.list_user_roles([]) == {}


@contract
async def count_active_super_admins_counts_live_users(h: StoreHarness) -> None:
    assert await h.store.count_active_super_admins() == 0
    admin, off, gone, plain, second = await new_users(h.store, "member", 5)
    for user in (admin, off, gone, second):
        await bind(h.store, SUPER_ADMIN_ROLE_ID, user_of(user.id))
    await bind(h.store, "role_admin", user_of(plain.id))
    await h.store.update_user(off.id, {"status": UserStatus.DISABLED})
    await h.store.soft_delete_user(gone.id, at(0))
    assert await h.store.count_active_super_admins() == 2


@contract
async def lock_super_admins_is_reentrant_within_transaction(h: StoreHarness) -> None:
    (admin,) = await new_users(h.store, "member", 1)
    await bind(h.store, SUPER_ADMIN_ROLE_ID, user_of(admin.id))
    await h.store.lock_super_admins()
    await h.store.lock_super_admins()
    assert await h.store.count_active_super_admins() == 1
    assert await h.store.remove_role_bindings(user_of(admin.id), [SUPER_ADMIN_ROLE_ID]) == 1
    assert await h.store.count_active_super_admins() == 0


# ---------------------------------------------------------------- 资源授权


@contract
async def resource_grant_upsert_get_list_delete(h: StoreHarness) -> None:
    me = user_of("usr_me")
    view = GrantRecord(KB, "kb_1", me, Level.VIEW, granted_by="usr_owner", granted_at=at(1))
    assert await h.store.upsert_resource_grant(view) == view
    stored = await h.store.get_resource_grant(KB, "kb_1", me)
    assert stored == view and isinstance(stored.level, Level)
    assert isinstance(stored.resource_type, ResourceType)
    assert isinstance(stored.subject.type, SubjectType)
    edit = replace(view, level=Level.EDIT, granted_by="usr_other", granted_at=at(5))
    assert await h.store.upsert_resource_grant(edit) == edit
    group_grant = GrantRecord(KB, "kb_1", group_of("grp_a"), Level.USE, None, at(2))
    everyone = GrantRecord(KB, "kb_1", EVERYONE, Level.VIEW, None, at(3))
    for grant in (
        group_grant,
        everyone,
        GrantRecord(KB, "kb_2", me, Level.MANAGE, None, at(4)),
        GrantRecord(ResourceType.AGENT, "kb_1", me, Level.MANAGE, None, at(4)),
    ):
        await h.store.upsert_resource_grant(grant)
    assert await h.store.list_resource_grants(KB, "kb_1") == [group_grant, everyone, edit]
    assert await h.store.get_resource_grant(KB, "kb_9", me) is None
    assert await h.store.delete_resource_grant(KB, "kb_1", EVERYONE) is True
    assert await h.store.delete_resource_grant(KB, "kb_1", EVERYONE) is False
    assert await h.store.delete_subject_grants(me) == 3
    assert await h.store.list_resource_grants(KB, "kb_1") == [group_grant]
    assert await h.store.delete_resource_grants(KB, "kb_1") == 1
    assert await h.store.delete_resource_grants(KB, "kb_1") == 0


@contract
async def resource_grant_rejects_invalid(h: StoreHarness) -> None:
    with pytest.raises(ValueError):
        await h.store.upsert_resource_grant(
            GrantRecord(KB, "kb_1", user_of("usr_x"), Level.OWNER, None, at(0))
        )
    with pytest.raises(ValueError):
        await h.store.upsert_resource_grant(
            GrantRecord(KB, "kb_1", Subject(SubjectType.EVERYONE, "all"), Level.VIEW, None, at(0))
        )
    assert await h.store.list_resource_grants(KB, "kb_1") == []


@contract
async def delete_subject_resource_grants_targets_listed_resources(h: StoreHarness) -> None:
    heir, other = user_of("usr_heir"), user_of("usr_other")
    same_id_group = group_of("usr_heir")
    agent = ResourceType.AGENT
    for grant in (
        GrantRecord(KB, "kb_1", heir, Level.EDIT, None, at(1)),
        GrantRecord(KB, "kb_2", heir, Level.VIEW, None, at(2)),
        GrantRecord(KB, "kb_3", heir, Level.MANAGE, None, at(3)),
        GrantRecord(KB, "kb_1", other, Level.USE, None, at(4)),
        GrantRecord(KB, "kb_1", same_id_group, Level.USE, None, at(5)),
        GrantRecord(agent, "ag_1", heir, Level.EDIT, None, at(6)),
        GrantRecord(agent, "kb_1", heir, Level.MANAGE, None, at(7)),
    ):
        await h.store.upsert_resource_grant(grant)
    assert await h.store.delete_subject_resource_grants(heir, []) == 0
    removed = await h.store.delete_subject_resource_grants(
        heir, [(KB, "kb_1"), (KB, "kb_2"), (agent, "ag_1"), (KB, "kb_9"), (KB, "kb_1")]
    )
    assert removed == 3
    assert await h.store.get_resource_grant(KB, "kb_1", heir) is None
    assert await h.store.get_resource_grant(KB, "kb_2", heir) is None
    assert await h.store.get_resource_grant(agent, "ag_1", heir) is None
    assert await h.store.get_resource_grant(KB, "kb_3", heir) is not None
    assert await h.store.get_resource_grant(agent, "kb_1", heir) is not None
    remaining = await h.store.list_resource_grants(KB, "kb_1")
    assert [grant.subject for grant in remaining] == [other, same_id_group]
    assert await h.store.delete_subject_resource_grants(heir, [(KB, "kb_1")]) == 0


@contract
async def max_grant_levels_across_subjects(h: StoreHarness) -> None:
    me = user_of("usr_me")
    for grant in (
        GrantRecord(KB, "kb_1", me, Level.VIEW, None, at(1)),
        GrantRecord(KB, "kb_1", group_of("grp_a"), Level.EDIT, None, at(2)),
        GrantRecord(KB, "kb_2", EVERYONE, Level.USE, None, at(3)),
        GrantRecord(KB, "kb_3", user_of("usr_other"), Level.MANAGE, None, at(4)),
        GrantRecord(ResourceType.AGENT, "kb_1", me, Level.MANAGE, None, at(5)),
    ):
        await h.store.upsert_resource_grant(grant)
    subjects = [me, group_of("grp_a"), EVERYONE]
    levels = await h.store.list_max_grant_levels(
        KB, ["kb_1", "kb_2", "kb_3", "kb_4", "kb_1"], subjects
    )
    assert levels == {"kb_1": Level.EDIT, "kb_2": Level.USE}
    assert all(isinstance(level, Level) for level in levels.values())
    assert await h.store.list_max_grant_levels(KB, [], subjects) == {}
    assert await h.store.list_max_grant_levels(KB, ["kb_1"], []) == {}
    agent_levels = await h.store.list_max_grant_levels(ResourceType.AGENT, ["kb_1"], subjects)
    assert agent_levels == {"kb_1": Level.MANAGE}
