"""SQL 版 IamStore：用真实 PostgreSQL 跑存储契约，并验证内存实现覆盖不到的部分。

- 写入顺序与外键：部门 → 闭包路径、角色 → 权限码，提交后在新会话里读回；
- 约束错误只回滚保存点，请求事务还能继续用；
- 批量读写的语句数固定，不随数据量、树深度增长（没有 N+1、没有循环里逐条写）；
- lock_super_admins、部门树写入的咨询锁让第二个事务等到第一个提交，并发移动部门不会绕成环；
- 同一用户并发占登录名额逐个生效：恰好放出上限个、只有一个触发锁定，其余都被锁定挡回；
  没到上限时一次计数也不丢；
- 闭包表经过多次移动后与上级链完全一致（含 depth）；
- 数据库会话时区不是 UTC 时，记录里的时间仍是 UTC；
- ensure_default_roles 幂等，且不覆盖管理员改过的角色。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC
from typing import Any

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.iam.permissions import DEFAULT_ROLES, EVERYONE, Level, ResourceType
from app.iam.ports import (
    BindingRecord,
    GrantRecord,
    GroupRecord,
    LoginLocked,
    LoginReserved,
    NewGroup,
    UserFilter,
    UserRecord,
)
from app.iam.repo import SqlAlchemyIamStore, ensure_default_roles
from app.iam.repo.roles import SUPER_ADMIN_LOCK_KEY
from app.iam.tables import RolePermissionTable, UserGroupClosureTable, UserTable
from tests.helpers.iam_store_contract import (
    ALL,
    CONTRACT_CASES,
    KB,
    ContractCase,
    StoreHarness,
    at,
    bind,
    case_id,
    group_of,
    new_group,
    new_role,
    new_user,
    new_users,
    user_of,
)


@pytest.mark.integration
@pytest.mark.parametrize("case", CONTRACT_CASES, ids=case_id)
async def test_pg_store_contract(case: ContractCase, pg_session: AsyncSession) -> None:
    await ensure_default_roles(pg_session)
    store = SqlAlchemyIamStore(pg_session)
    await case(
        StoreHarness(store=store, capped=lambda cap: SqlAlchemyIamStore(pg_session, total_cap=cap))
    )


SAVEPOINT_STATEMENTS = ("SAVEPOINT", "RELEASE SAVEPOINT", "ROLLBACK TO SAVEPOINT")
# bigint 形式的咨询锁在 pg_locks 里拆成 classid（高 32 位）、objid（低 32 位），objsubid = 1
HELD_SUPER_ADMIN_LOCKS = text(
    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted AND objsubid = 1 "
    "AND ((classid::bigint << 32) | objid::bigint) = :key"
)
# 正在等锁的后端数。排队等同一行时，第一个等持锁事务结束（事务 id 锁），其余排在它后面（元组锁）
LOCK_WAITERS = text("SELECT count(DISTINCT pid) FROM pg_locks WHERE NOT granted")
# 闸门 1 + 调用 11 + 轮询 1 = 13 个连接，在连接池默认上限 15 以内
RACE_MAX_FAILURES = 8
RACE_EXTRA_CALLS = 3
RACE_NOW = at(0)
RACE_LOCKED_UNTIL = at(15)
RACE_TIMEOUT_SECONDS = 10
RACE_POLL_SECONDS = 0.01


@contextmanager
def recorded_statements(engine: AsyncEngine) -> Iterator[list[str]]:
    """记录发到数据库的语句；保存点的开启 / 释放是写入保护，不算数据语句。"""
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if not statement.lstrip().upper().startswith(SAVEPOINT_STATEMENTS):
            statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)


async def statement_count(engine: AsyncEngine, call: Callable[[], Awaitable[object]]) -> int:
    with recorded_statements(engine) as statements:
        await call()
    return len(statements)


def expected_closure(groups: list[GroupRecord]) -> set[tuple[str, str, int]]:
    """按上级链推出应有的全部 (祖先, 后代, 深度)。"""
    parents = {group.id: group.parent_id for group in groups}
    paths: set[tuple[str, str, int]] = set()
    for group_id in parents:
        current: str | None = group_id
        depth = 0
        while current is not None:
            paths.add((current, group_id, depth))
            current, depth = parents[current], depth + 1
    return paths


async def closure_rows(session: AsyncSession) -> set[tuple[str, str, int]]:
    closure = UserGroupClosureTable
    stmt = select(closure.ancestor_id, closure.descendant_id, closure.depth)
    rows = (await session.execute(stmt)).all()
    return {(ancestor, descendant, depth) for ancestor, descendant, depth in rows}


async def permission_count(session: AsyncSession, role_id: str) -> int:
    stmt = select(func.count()).where(RolePermissionTable.role_id == role_id)
    return int((await session.execute(stmt)).scalar_one())


async def committed_user(factory: async_sessionmaker[AsyncSession]) -> UserRecord:
    async with factory() as session:
        user = await new_user(SqlAlchemyIamStore(session), "alice")
        await session.commit()
    return user


async def reload_user(factory: async_sessionmaker[AsyncSession], user_id: str) -> UserRecord:
    async with factory() as session:
        user = await SqlAlchemyIamStore(session).get_user(user_id)
    assert user is not None
    return user


async def lock_waiters(engine: AsyncEngine) -> int:
    """每次用新连接查：在同一个事务里反复查系统视图，可能读到事务内缓存的旧状态。"""
    async with engine.connect() as conn:
        return int((await conn.execute(LOCK_WAITERS)).scalar_one())


async def wait_for_lock_waiters(
    engine: AsyncEngine, expected: int, racing: asyncio.Future[Any]
) -> int:
    """轮询到 expected 个后端都在等锁，或这批调用提前结束；返回最后一次看到的等锁人数。

    等的是数据库里的状态，进程内没有可以 await 的事件，只能隔一小段时间查一次（同 core.locking）。
    """
    async with asyncio.timeout(RACE_TIMEOUT_SECONDS):
        while True:
            waiting = await lock_waiters(engine)
            if waiting >= expected or racing.done():
                return waiting
            await asyncio.sleep(RACE_POLL_SECONDS)


async def race_reservations(
    factory: async_sessionmaker[AsyncSession], engine: AsyncEngine, user_id: str, calls: int
) -> list[LoginReserved | LoginLocked]:
    """calls 个独立会话同时对同一用户占一次登录名额，各自提交；返回各次的结果。

    闸门：先由另一个事务锁住这一行，再用 gather 一次发出全部调用，等它们都卡在这把行锁上
    （确实同时在途）才开闸。这样每条语句开始时的快照里都是同一个旧计数、都没锁定：原子实现
    必须等前一个提交、按最新版本重新判断才能算对；先读后写的实现在这里必然多放、丢计数。
    """

    async def attempt() -> LoginReserved | LoginLocked | None:
        async with factory() as session:
            result = await SqlAlchemyIamStore(session).reserve_login_attempt(
                user_id,
                max_failures=RACE_MAX_FAILURES,
                now=RACE_NOW,
                locked_until=RACE_LOCKED_UNTIL,
            )
            await session.commit()
            return result

    async with factory() as gate:
        await gate.execute(select(UserTable.id).where(UserTable.id == user_id).with_for_update())
        racing = asyncio.gather(*(attempt() for _ in range(calls)))
        in_flight = await wait_for_lock_waiters(engine, calls, racing)
        await gate.rollback()
    results = await asyncio.wait_for(racing, RACE_TIMEOUT_SECONDS)
    assert in_flight == calls, "开闸前全部调用都应卡在行锁上，否则不算真正并发"
    found = [result for result in results if result is not None]
    assert len(found) == calls
    return found


@pytest.mark.integration
async def test_writes_follow_fk_order_and_commit(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_session_factory() as session:
        await ensure_default_roles(session)
        store = SqlAlchemyIamStore(session)
        root = await new_group(store, "总部")
        dept = await new_group(store, "研发", root.id)
        team = await new_group(store, "平台", dept.id)
        other = await new_group(store, "市场")
        role = await new_role(store, "运营", "iam.user.read", "audit.log.read")
        await store.update_role(role.id, {"permissions": frozenset({"model.read", "tool.read"})})
        await store.move_group(dept.id, other.id)
        user = await new_user(store, "alice")
        await store.set_user_groups(user.id, [team.id])
        await bind(store, role.id, group_of(team.id))
        await session.commit()
    async with pg_session_factory() as session:
        store = SqlAlchemyIamStore(session)
        assert await store.list_ancestor_group_ids([team.id]) == {team.id, dept.id, other.id}
        fetched = await store.get_role(role.id)
        assert fetched is not None and fetched.permissions == {"model.read", "tool.read"}
        roles = await store.list_roles_for_subjects([group_of(team.id), group_of(dept.id)])
        assert [found.id for found in roles] == [role.id]
        assert await store.list_user_group_ids(user.id) == {team.id}
        assert await closure_rows(session) == expected_closure(await store.list_groups())


@pytest.mark.integration
async def test_constraint_errors_keep_transaction_usable(pg_session: AsyncSession) -> None:
    await ensure_default_roles(pg_session)
    store = SqlAlchemyIamStore(pg_session)
    with pytest.raises(IntegrityError):
        await store.create_group(NewGroup(name="研发", parent_id="grp_missing"))
    with pytest.raises(IntegrityError):
        await store.add_role_binding(BindingRecord("role_missing", user_of("usr_x"), None, at(0)))
    with pytest.raises(IntegrityError):
        await store.add_role_bindings(
            [
                BindingRecord("role_builder", user_of("usr_x"), None, at(0)),
                BindingRecord("role_missing", user_of("usr_x"), None, at(0)),
            ]
        )
    assert await store.list_role_bindings("role_builder") == []
    group = await new_group(store, "研发")
    assert await store.list_groups() == [group]
    assert await closure_rows(pg_session) == {(group.id, group.id, 0)}
    with pytest.raises(IntegrityError):
        await store.move_group(group.id, "grp_missing")
    assert await store.get_group(group.id) == group
    assert await closure_rows(pg_session) == {(group.id, group.id, 0)}
    child = await new_group(store, "平台", group.id)
    for new_parent in (group.id, child.id):
        with pytest.raises(IntegrityError):
            await store.move_group(group.id, new_parent)
    assert await store.get_group(group.id) == group
    assert await closure_rows(pg_session) == expected_closure(await store.list_groups())


@pytest.mark.integration
async def test_closure_table_matches_parent_links(pg_session: AsyncSession) -> None:
    store = SqlAlchemyIamStore(pg_session)
    a = await new_group(store, "甲")
    a1 = await new_group(store, "甲一", a.id)
    a2 = await new_group(store, "甲二", a1.id)
    await new_group(store, "甲三", a2.id)
    b = await new_group(store, "乙")
    b1 = await new_group(store, "乙一", b.id)
    await store.move_group(a2.id, b1.id)
    await store.move_group(a1.id, None)
    await store.move_group(b.id, a1.id)
    await store.move_group(a2.id, a.id)
    assert await closure_rows(pg_session) == expected_closure(await store.list_groups())


@pytest.mark.integration
async def test_tree_writes_use_constant_statements(
    pg_session: AsyncSession, pg_engine: AsyncEngine
) -> None:
    store = SqlAlchemyIamStore(pg_session)
    shallow = await new_group(store, "浅")
    deep = await new_group(store, "深一")
    for name in ("深二", "深三", "深四", "深五"):
        deep = await new_group(store, name, deep.id)
    near = await statement_count(pg_engine, lambda: new_group(store, "子", shallow.id))
    far = await statement_count(pg_engine, lambda: new_group(store, "子", deep.id))
    assert near == far
    single = await new_group(store, "单独")
    subtree = await new_group(store, "子树")
    for name in ("枝一", "枝二", "枝三"):
        await new_group(store, name, subtree.id)
    move_single = await statement_count(pg_engine, lambda: store.move_group(single.id, deep.id))
    move_tree = await statement_count(pg_engine, lambda: store.move_group(subtree.id, deep.id))
    assert move_single == move_tree
    assert await closure_rows(pg_session) == expected_closure(await store.list_groups())


@pytest.mark.integration
async def test_batch_calls_use_constant_statements(
    pg_session: AsyncSession, pg_engine: AsyncEngine
) -> None:
    await ensure_default_roles(pg_session)
    store = SqlAlchemyIamStore(pg_session)
    users = await new_users(store, "member", 6)
    groups = [await new_group(store, f"部门{n}") for n in range(3)]
    role = await new_role(store, "运营", "iam.user.read")
    for user in users:
        await store.set_user_groups(user.id, [group.id for group in groups])
        await bind(store, role.id, user_of(user.id))
        await bind(store, "role_builder", user_of(user.id))
        grant = GrantRecord(KB, user.id, EVERYONE, Level.USE, None, at(0))
        await store.upsert_resource_grant(grant)
    user_ids = [user.id for user in users]
    subjects = [user_of(uid) for uid in user_ids] + [group_of(group.id) for group in groups]
    role_ids = [role.id, "role_builder", "role_auditor"]
    new_bindings = [
        BindingRecord(role_id, subject, None, at(1)) for role_id in role_ids for subject in subjects
    ]
    resources = [(KB, uid) for uid in user_ids] + [(ResourceType.AGENT, uid) for uid in user_ids]
    expected: dict[str, tuple[Callable[[], Awaitable[object]], int]] = {
        "list_user_roles": (lambda: store.list_user_roles(user_ids), 2),
        "list_roles": (store.list_roles, 2),
        "list_roles_for_subjects": (lambda: store.list_roles_for_subjects(subjects), 2),
        "list_groups_for_users": (lambda: store.list_groups_for_users(user_ids), 1),
        "count_members_by_group": (store.count_members_by_group, 1),
        "count_bindings_by_role": (store.count_bindings_by_role, 1),
        "list_max_grant_levels": (lambda: store.list_max_grant_levels(KB, user_ids, subjects), 1),
        "list_users": (lambda: store.list_users(UserFilter(role_id=role.id), ALL), 2),
        "add_group_members": (lambda: store.add_group_members(groups[0].id, user_ids), 1),
        "add_role_bindings(空)": (lambda: store.add_role_bindings([]), 0),
        "add_role_bindings": (lambda: store.add_role_bindings(new_bindings), 1),
        "remove_role_bindings(空)": (lambda: store.remove_role_bindings(subjects[0], []), 0),
        "remove_role_bindings": (lambda: store.remove_role_bindings(subjects[0], role_ids), 1),
        "lock_super_admins": (store.lock_super_admins, 1),
        "delete_subject_resource_grants(空)": (
            lambda: store.delete_subject_resource_grants(EVERYONE, []),
            0,
        ),
        "delete_subject_resource_grants": (
            lambda: store.delete_subject_resource_grants(EVERYONE, resources),
            1,
        ),
    }
    counts = {name: await statement_count(pg_engine, call) for name, (call, _) in expected.items()}
    assert counts == {name: limit for name, (_, limit) in expected.items()}
    assert await store.list_max_grant_levels(KB, user_ids, [EVERYONE]) == {}
    bound = await store.list_roles_for_subjects(subjects[1:])
    assert {found.id for found in bound} == set(role_ids)


@pytest.mark.integration
async def test_lock_super_admins_blocks_second_transaction_until_commit(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_session_factory() as first, pg_session_factory() as second:
        await SqlAlchemyIamStore(first).lock_super_admins()
        held = await first.execute(HELD_SUPER_ADMIN_LOCKS, {"key": SUPER_ADMIN_LOCK_KEY})
        assert held.scalar_one() == 1
        # 锁被占着时，第二个事务等不到锁：用 lock_timeout 让它限时报错，不靠睡眠猜时机
        await second.execute(text("SET LOCAL lock_timeout = '200ms'"))
        with pytest.raises(DBAPIError, match="lock timeout"):
            await SqlAlchemyIamStore(second).lock_super_admins()
        await second.rollback()
        await second.execute(text("SET LOCAL lock_timeout = '5s'"))
        waiting = asyncio.create_task(SqlAlchemyIamStore(second).lock_super_admins())
        done, _ = await asyncio.wait({waiting}, timeout=0.2)
        assert not done, "第一个事务提交前，第二个事务不应拿到锁"
        await first.commit()
        await asyncio.wait_for(waiting, timeout=5)
        await second.commit()


@pytest.mark.integration
async def test_concurrent_moves_cannot_form_cycle(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_session_factory() as session:
        store = SqlAlchemyIamStore(session)
        a = await new_group(store, "甲")
        b = await new_group(store, "乙")
        await session.commit()
    async with pg_session_factory() as first, pg_session_factory() as second:
        await SqlAlchemyIamStore(first).move_group(a.id, b.id)
        # 第二个事务按旧快照会以为乙还是根部门；它要等第一个提交，再按新路径发现成环
        waiting = asyncio.create_task(SqlAlchemyIamStore(second).move_group(b.id, a.id))
        done, _ = await asyncio.wait({waiting}, timeout=0.2)
        assert not done, "第一个移动提交前，第二个移动不应开始改部门树"
        await first.commit()
        with pytest.raises(IntegrityError):
            await asyncio.wait_for(waiting, timeout=5)
        await second.rollback()
    async with pg_session_factory() as session:
        store = SqlAlchemyIamStore(session)
        groups = await store.list_groups()
        assert {group.id: group.parent_id for group in groups} == {a.id: b.id, b.id: None}
        assert await closure_rows(session) == expected_closure(groups)


@pytest.mark.integration
async def test_concurrent_reservations_admit_exactly_max_failures(
    pg_session_factory: async_sessionmaker[AsyncSession], pg_engine: AsyncEngine
) -> None:
    user = await committed_user(pg_session_factory)
    calls = RACE_MAX_FAILURES + RACE_EXTRA_CALLS
    results = await race_reservations(pg_session_factory, pg_engine, user.id, calls)
    reserved = [r for r in results if isinstance(r, LoginReserved)]
    # 名额逐个发放：恰好放出 1..上限，只有第上限个触发锁定，其余都被这把锁挡回
    assert sorted(r.attempt for r in reserved) == list(range(1, RACE_MAX_FAILURES + 1))
    assert [r.attempt for r in reserved if r.locks] == [RACE_MAX_FAILURES]
    assert results.count(LoginLocked()) == RACE_EXTRA_CALLS
    final = await reload_user(pg_session_factory, user.id)
    assert (final.failed_login_count, final.locked_until) == (0, RACE_LOCKED_UNTIL)
    assert final.updated_at > user.updated_at


@pytest.mark.integration
async def test_concurrent_reservations_below_limit_lose_no_count(
    pg_session_factory: async_sessionmaker[AsyncSession], pg_engine: AsyncEngine
) -> None:
    calls = RACE_MAX_FAILURES - 1
    user = await committed_user(pg_session_factory)
    results = await race_reservations(pg_session_factory, pg_engine, user.id, calls)
    reserved = [r for r in results if isinstance(r, LoginReserved)]
    assert sorted(r.attempt for r in reserved) == list(range(1, calls + 1))
    assert not any(r.locks for r in reserved)
    final = await reload_user(pg_session_factory, user.id)
    assert (final.failed_login_count, final.locked_until) == (calls, None)


@pytest.mark.integration
async def test_records_are_utc_when_session_timezone_differs(pg_session: AsyncSession) -> None:
    await pg_session.execute(text("SET LOCAL TIME ZONE 'Asia/Shanghai'"))
    store = SqlAlchemyIamStore(pg_session)
    user = await new_user(store, "alice")
    fetched = await store.get_user(user.id)
    assert fetched is not None and fetched == user
    assert fetched.created_at.tzinfo is UTC and fetched.updated_at.tzinfo is UTC
    group = await new_group(store, "研发")
    assert group.created_at.tzinfo is UTC


@pytest.mark.integration
async def test_ensure_default_roles_is_idempotent_and_keeps_edits(
    pg_session: AsyncSession,
) -> None:
    await ensure_default_roles(pg_session)
    await ensure_default_roles(pg_session)
    store = SqlAlchemyIamStore(pg_session)
    seeds = {seed.id: seed.permissions for seed in DEFAULT_ROLES}
    assert {role.id: role.permissions for role in await store.list_roles()} == seeds
    await store.update_role("role_admin", {"permissions": frozenset({"iam.user.read"})})
    await store.delete_role("role_builder")
    await ensure_default_roles(pg_session)
    admin = await store.get_role("role_admin")
    builder = await store.get_role("role_builder")
    assert admin is not None and admin.permissions == {"iam.user.read"}
    assert builder is not None and builder.permissions == seeds["role_builder"]
    assert await permission_count(pg_session, "role_admin") == 1
    assert await permission_count(pg_session, "role_builder") == len(seeds["role_builder"])
