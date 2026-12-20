"""命令行账号操作的业务函数（设计 3.7）：建超级管理员、重置密码；以及建好的超级管理员走一遍登录。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from http import HTTPStatus

import pytest

from app.core.config import Settings
from app.iam.api.auth import router
from app.iam.bootstrap import BootstrapError, create_super_admin, reset_password
from app.iam.passwords import hash_password, password_policy_violation, verify_password
from app.iam.permissions import PERMISSION_CODES
from app.iam.principal import load_effective_access
from app.iam.sessions import RedisSessionStore
from tests.conftest import FakeAsyncRedis
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.iam_app import build_iam_app
from tests.helpers.iam_auth_support import (
    PASSWORD,
    PROBE_URL,
    audit_text,
    post_login,
    probe_router,
)
from tests.helpers.iam_memory_store import InMemoryIamStore

pytestmark = pytest.mark.unit

MIN_LENGTH = 15
IDLE_SECONDS = 3600
ABSOLUTE_SECONDS = 86400


@pytest.fixture
def sessions() -> RedisSessionStore:
    return RedisSessionStore(
        FakeAsyncRedis(), idle_seconds=IDLE_SECONDS, absolute_seconds=ABSOLUTE_SECONDS
    )


# ---------------------------------------------------------------- 建超级管理员


async def test_create_super_admin_binds_role_and_forces_password_change() -> None:
    store, audit = InMemoryIamStore(), MemoryAuditSink()
    user, initial = await create_super_admin(
        store, audit, username="  Root ", display_name=None, min_length=MIN_LENGTH
    )

    assert (user.username, user.display_name) == ("root", "root")
    assert user.must_change_password is True
    assert len(initial) >= MIN_LENGTH
    assert password_policy_violation(initial, username="root", min_length=MIN_LENGTH) is None
    assert user.password_hash is not None
    assert await verify_password(user.password_hash, initial)
    assert (await load_effective_access(store, user.id)).is_super_admin is True
    assert await store.count_active_super_admins() == 1

    [row] = audit.rows
    assert (row.action, row.category, row.outcome) == (
        "iam.bootstrap.super_admin",
        "iam",
        "success",
    )
    assert (row.actor_type, row.actor_id) == ("system", None)
    assert (row.resource_type, row.resource_id, row.resource_name) == ("user", user.id, "root")
    assert row.summary == {"username": "root"}
    text = audit_text(audit.all_rows())
    assert initial not in text
    assert user.password_hash not in text


async def test_create_super_admin_keeps_given_display_name() -> None:
    store = InMemoryIamStore()
    user, _ = await create_super_admin(
        store,
        MemoryAuditSink(),
        username="root",
        display_name=" 平台管理员 ",
        min_length=MIN_LENGTH,
    )
    assert user.display_name == "平台管理员"


async def test_create_super_admin_rejects_existing_username() -> None:
    store, audit = InMemoryIamStore(), MemoryAuditSink()
    await store.seed_user("root")
    with pytest.raises(BootstrapError, match="用户名已存在"):
        await create_super_admin(
            store, audit, username="ROOT", display_name=None, min_length=MIN_LENGTH
        )
    assert audit.all_rows() == []
    assert await store.count_active_super_admins() == 0


@pytest.mark.parametrize("username", ["ab", "-root", "root admin", "管理员", "a" * 65])
async def test_create_super_admin_rejects_invalid_username(username: str) -> None:
    store = InMemoryIamStore()
    with pytest.raises(BootstrapError, match="用户名只能"):
        await create_super_admin(
            store, MemoryAuditSink(), username=username, display_name=None, min_length=MIN_LENGTH
        )
    assert await store.count_active_super_admins() == 0


async def test_create_super_admin_uses_the_shared_name_rule() -> None:
    """显示名与接口建号同一套规则（app.iam.schemas.names）：NFC、去首尾空白、拒绝不可见字符。"""
    user, _ = await create_super_admin(
        InMemoryIamStore(),
        MemoryAuditSink(),
        username="root",
        display_name="\u3000Rene\u0301\u3000",
        min_length=MIN_LENGTH,
    )
    assert user.display_name == "René"
    with pytest.raises(BootstrapError, match="U\\+202E"):
        await create_super_admin(
            InMemoryIamStore(),
            MemoryAuditSink(),
            username="root",
            display_name="管理员\u202e",
            min_length=MIN_LENGTH,
        )


async def test_create_super_admin_rejects_too_long_display_name() -> None:
    with pytest.raises(BootstrapError, match="显示名"):
        await create_super_admin(
            InMemoryIamStore(),
            MemoryAuditSink(),
            username="root",
            display_name="名" * 129,
            min_length=MIN_LENGTH,
        )


async def test_create_super_admin_requires_migrated_roles() -> None:
    store, audit = InMemoryIamStore(seed_default_roles=False), MemoryAuditSink()
    with pytest.raises(BootstrapError, match=r"alembic upgrade head"):
        await create_super_admin(
            store, audit, username="root", display_name=None, min_length=MIN_LENGTH
        )
    assert await store.get_user_by_username("root") is None
    assert audit.all_rows() == []


# ---------------------------------------------------------------- 重置密码


async def test_reset_password_unlocks_forces_change_and_revokes_sessions(
    sessions: RedisSessionStore,
) -> None:
    store, audit = InMemoryIamStore(), MemoryAuditSink()
    user = await store.seed_user("alice", password_hash=await hash_password(PASSWORD))
    await store.update_user(
        user.id,
        {"failed_login_count": 4, "locked_until": datetime.now(UTC) + timedelta(minutes=10)},
    )
    first, _ = await sessions.create_session(user.id, ip=None, user_agent=None)
    second, _ = await sessions.create_session(user.id, ip=None, user_agent=None)

    updated, initial = await reset_password(
        store, sessions, audit, username=" ALICE ", min_length=MIN_LENGTH
    )

    assert (updated.failed_login_count, updated.locked_until) == (0, None)
    assert updated.must_change_password is True
    assert store.password_changed_at(user.id) is not None
    assert password_policy_violation(initial, username="alice", min_length=MIN_LENGTH) is None
    assert updated.password_hash is not None
    assert await verify_password(updated.password_hash, initial)
    assert not await verify_password(updated.password_hash, PASSWORD)
    assert await sessions.resolve_session(first) is None
    assert await sessions.resolve_session(second) is None

    [row] = audit.rows
    assert (row.action, row.category, row.actor_type, row.actor_id) == (
        "iam.user.reset_password",
        "iam",
        "system",
        None,
    )
    assert (row.resource_type, row.resource_id) == ("user", user.id)
    assert row.summary == {"revoked_sessions": 2}
    text = audit_text(audit.all_rows())
    assert initial not in text
    assert updated.password_hash not in text


async def test_reset_password_rejects_unknown_user(sessions: RedisSessionStore) -> None:
    audit = MemoryAuditSink()
    with pytest.raises(BootstrapError, match="用户不存在"):
        await reset_password(
            InMemoryIamStore(), sessions, audit, username="nobody", min_length=MIN_LENGTH
        )
    assert audit.all_rows() == []


# ---------------------------------------------------------------- 与登录接口衔接


async def test_bootstrapped_admin_logs_in_and_must_change_password(
    test_settings: Settings,
) -> None:
    async with build_iam_app(router, probe_router, settings=test_settings) as h:
        _, initial = await create_super_admin(
            h.store,
            h.audit,
            username="root",
            display_name="超级管理员",
            min_length=test_settings.password_min_length,
        )
        client = h.client()
        resp = await post_login(client, "root", initial)
        assert resp.status_code == HTTPStatus.OK
        body = resp.json()
        assert (body["is_super_admin"], body["must_change_password"]) == (True, True)
        assert body["permissions"] == sorted(PERMISSION_CODES)
        blocked = await client.get(PROBE_URL)
        assert blocked.json()["code"] == "PASSWORD_CHANGE_REQUIRED"
