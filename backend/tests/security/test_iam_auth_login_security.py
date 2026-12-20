"""登录认证的安全性质：账号枚举、会话固定、CSRF、按 IP 只计失败的限流、审计逐分支记录且不含机密。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from http import HTTPStatus

import httpx
import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from app.core.audit import AuditLogTable
from app.core.config import Settings
from app.iam import auth_service
from app.iam.api.auth import router
from app.iam.auth_limits import (
    LOGIN_BUCKET_CAPACITY,
    LOGIN_BUCKET_PREFIX,
    LOGIN_REFILL_SECONDS,
)
from app.iam.deps import PUBLIC_API_ROUTES, guard_label
from app.iam.passwords import dummy_verify
from app.iam.ports import UserStatus
from app.iam.sessions import session_id_for_token
from tests.helpers.iam_app import CSRF_HEADERS, TEST_CLIENT_IP, IamTestApp, build_iam_app
from tests.helpers.iam_auth_support import (
    LOGIN_URL,
    LOGOUT_URL,
    ME_URL,
    NEW_PASSWORD,
    PASSWORD,
    PASSWORD_URL,
    WRONG_PASSWORD,
    audit_text,
    post_login,
    session_cookies,
)

pytestmark = pytest.mark.security

OTHER_CLIENT = ("10.0.0.2", 50000)
TOO_SHORT = "tiny-secret"


async def drain_login_bucket(h: IamTestApp, ip: str = TEST_CLIENT_IP, *, leave: int = 0) -> None:
    """把这个 IP 的登录失败桶扣到只剩 leave 个令牌。"""
    limiter = h.app.state.redis.limiter
    for _ in range(LOGIN_BUCKET_CAPACITY - leave):
        await limiter.consume(
            f"{LOGIN_BUCKET_PREFIX}{ip}",
            capacity=LOGIN_BUCKET_CAPACITY,
            refill_rate_per_sec=1 / LOGIN_REFILL_SECONDS,
        )


async def login_budget(h: IamTestApp, ip: str = TEST_CLIENT_IP) -> int:
    """这个 IP 的登录失败桶此刻还剩几个令牌（只查看，不扣）。"""
    decision = await h.app.state.redis.limiter.peek(
        f"{LOGIN_BUCKET_PREFIX}{ip}",
        capacity=LOGIN_BUCKET_CAPACITY,
        refill_rate_per_sec=1 / LOGIN_REFILL_SECONDS,
    )
    return decision.remaining


# ---------------------------------------------------------------- 守卫


def _guard_labels(dependant: Dependant) -> set[str]:
    labels: set[str] = set()
    pending = [dependant]
    while pending:
        current = pending.pop()
        label = guard_label(current.call) if current.call is not None else None
        if label is not None:
            labels.add(label)
        pending.extend(current.dependencies)
    return labels


def test_auth_routes_are_public_or_require_a_session() -> None:
    """只有登录、退出是公开接口；me 与改密要求会话（允许待改密）。"""
    guards = {
        (method, route.path): _guard_labels(route.dependant)
        for route in router.routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
    }
    assert guards == {
        ("POST", LOGIN_URL): set(),
        ("POST", LOGOUT_URL): set(),
        ("GET", ME_URL): {"authenticated:pending"},
        ("POST", PASSWORD_URL): {"authenticated:pending"},
    }
    public = {key for key, labels in guards.items() if not labels}
    assert public <= PUBLIC_API_ROUTES


# ---------------------------------------------------------------- 账号枚举


async def test_unknown_user_and_wrong_password_are_indistinguishable(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    dummy_calls: list[str] = []

    async def spy(plain: str) -> None:
        dummy_calls.append(plain)
        await dummy_verify(plain)

    monkeypatch.setattr(auth_service, "dummy_verify", spy)
    async with build_iam_app(router, settings=test_settings) as h:
        await h.create_user("alice", password=PASSWORD)
        client = h.client()
        unknown = await post_login(client, "nobody", WRONG_PASSWORD)
        wrong = await post_login(client, "alice", WRONG_PASSWORD)

    assert unknown.status_code == wrong.status_code == HTTPStatus.UNAUTHORIZED
    assert unknown.headers.multi_items() == wrong.headers.multi_items()
    assert unknown.content == wrong.content
    assert unknown.json() == {
        "type": "about:blank",
        "title": "账号或密码错误",
        "status": HTTPStatus.UNAUTHORIZED,
        "instance": LOGIN_URL,
        "code": "INVALID_CREDENTIALS",
    }
    # 不存在的账号也做一次同等代价的假校验，存在的账号走真校验
    assert dummy_calls == [WRONG_PASSWORD]


# ---------------------------------------------------------------- 会话固定


async def test_login_revokes_the_session_cookie_it_arrived_with(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        alice = await h.create_user("alice", password=PASSWORD)
        mallory = await h.create_user("mallory")
        planted = await h.login(mallory)  # 攻击者把自己的会话种进受害者浏览器
        other_device = await h.login(alice)

        client = h.client(token=planted.token)
        resp = await post_login(client, "alice", PASSWORD)
        assert resp.status_code == HTTPStatus.OK
        [issued] = session_cookies(resp)
        assert issued.value != planted.token
        assert await h.sessions.resolve_session(planted.token) is None
        assert (await client.get(ME_URL)).json()["user"]["id"] == alice.id

        # 自己在本浏览器的旧会话同样作废；没带来的其他设备会话不受影响
        relogin = await post_login(h.client(token=issued.value), "alice", PASSWORD)
        assert relogin.status_code == HTTPStatus.OK
        assert await h.sessions.resolve_session(issued.value) is None
        assert await h.sessions.resolve_session(other_device.token) is not None


# ---------------------------------------------------------------- CSRF


@pytest.mark.parametrize("url", [LOGIN_URL, LOGOUT_URL, PASSWORD_URL])
async def test_writes_without_csrf_header_are_rejected(test_settings: Settings, url: str) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        alice = await h.create_user("alice", password=PASSWORD)
        logged = await h.login(alice, csrf_header=False)
        body = {
            "username": "alice",
            "password": PASSWORD,
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
        }
        resp = await logged.client.post(url, json=body)
        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert resp.json()["code"] == "CSRF_REJECTED"
        assert session_cookies(resp) == []
        assert h.audit.all_rows() == []
        assert await h.sessions.resolve_session(logged.token) is not None


# ---------------------------------------------------------------- 限流


async def test_login_attempts_are_rate_limited_per_ip(test_settings: Settings) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD)
        client = h.client()
        for i in range(LOGIN_BUCKET_CAPACITY):
            resp = await post_login(client, f"nobody{i}", WRONG_PASSWORD)
            assert resp.status_code == HTTPStatus.UNAUTHORIZED

        for _ in range(2):
            limited = await post_login(client, "alice", PASSWORD)
            assert limited.status_code == HTTPStatus.TOO_MANY_REQUESTS
            assert limited.json()["code"] == "TOO_MANY_ATTEMPTS"
            assert session_cookies(limited) == []
        # 限流在查用户之前：账号状态没有被碰过
        current = await h.store.get_user(user.id)
        assert current is not None
        assert (current.failed_login_count, current.last_login_at) == (0, None)
        # 连续被限流只记一条审计
        throttled = [r for r in h.audit.all_rows() if r.error_code == "TOO_MANY_ATTEMPTS"]
        assert len(throttled) == 1

        transport = httpx.ASGITransport(app=h.app, client=OTHER_CLIENT)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=CSRF_HEADERS
        ) as elsewhere:
            assert (await post_login(elsewhere, "alice", PASSWORD)).status_code == HTTPStatus.OK


async def test_only_failed_logins_count_against_the_ip(test_settings: Settings) -> None:
    """整个办公室共用一个出口 IP：成功、停用、锁定都不扣令牌，只有账号或密码错误才扣。"""
    async with build_iam_app(router, settings=test_settings) as h:
        await h.create_user("alice", password=PASSWORD)
        bob = await h.create_user("bob", password=PASSWORD)
        await h.store.update_user(bob.id, {"status": UserStatus.DISABLED})
        carol = await h.create_user("carol", password=PASSWORD)
        await h.store.update_user(
            carol.id, {"locked_until": datetime.now(UTC) + timedelta(minutes=5)}
        )
        client = h.client()
        await drain_login_bucket(h, leave=1)

        not_counted = [
            ("alice", HTTPStatus.OK),
            ("alice", HTTPStatus.OK),
            ("bob", HTTPStatus.FORBIDDEN),
            ("carol", HTTPStatus.TOO_MANY_REQUESTS),
            ("carol", HTTPStatus.TOO_MANY_REQUESTS),
        ]
        for username, status in not_counted:
            assert (await post_login(client, username, PASSWORD)).status_code == status
            assert await login_budget(h) == 1

        # 最后一个令牌扣给这次失败；之后连正确密码也先被挡住，账号状态不被碰
        wrong = await post_login(client, "alice", WRONG_PASSWORD)
        assert wrong.status_code == HTTPStatus.UNAUTHORIZED
        assert await login_budget(h) == 0
        limited = await post_login(client, "alice", PASSWORD)
        assert limited.status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert limited.json()["code"] == "TOO_MANY_ATTEMPTS"
        current = await h.store.get_user_by_username("alice")
        assert current is not None and current.failed_login_count == 1


async def test_unknown_users_count_against_the_ip_like_wrong_passwords(
    test_settings: Settings,
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        client = h.client()
        await drain_login_bucket(h, leave=2)
        assert (await post_login(client, "nobody", WRONG_PASSWORD)).status_code == (
            HTTPStatus.UNAUTHORIZED
        )
        assert await login_budget(h) == 1


async def test_a_rate_limiter_outage_still_counts_the_failure_towards_lockout(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """失败已计入账号、审计已写；之后扣令牌出错不能让请求失败（那样事务回滚，次数就丢了）。"""
    async with build_iam_app(router, settings=test_settings) as h:
        alice = await h.create_user("alice", password=PASSWORD)
        limiter = h.app.state.redis.limiter

        async def broken(*_args: object, **_kwargs: object) -> None:
            raise ConnectionError("redis down")

        monkeypatch.setattr(limiter, "consume", broken)
        resp = await post_login(h.client(), "alice", WRONG_PASSWORD)
        assert resp.status_code == HTTPStatus.UNAUTHORIZED
        current = await h.store.get_user(alice.id)
        assert current is not None and current.failed_login_count == 1
        assert [row.error_code for row in h.audit.all_rows()] == ["INVALID_CREDENTIALS"]


async def test_attempts_on_a_locked_account_are_audited_once_a_minute(
    test_settings: Settings,
) -> None:
    """锁定期内的请求不扣 IP 的令牌，审计按账号节流，免得刷一个已锁账号把审计表写满。"""
    async with build_iam_app(router, settings=test_settings) as h:
        carol = await h.create_user("carol", password=PASSWORD)
        dave = await h.create_user("dave", password=PASSWORD)
        until = datetime.now(UTC) + timedelta(minutes=5)
        for user in (carol, dave):
            await h.store.update_user(user.id, {"locked_until": until})
        client = h.client()
        for username in ("carol", "carol", "carol", "dave"):
            resp = await post_login(client, username, WRONG_PASSWORD)
            assert resp.json()["code"] == "ACCOUNT_LOCKED"
        rows = h.audit.all_rows()
        assert [(row.error_code, row.resource_id) for row in rows] == [
            ("ACCOUNT_LOCKED", carol.id),
            ("ACCOUNT_LOCKED", dave.id),
        ]


# ---------------------------------------------------------------- 审计


async def test_every_login_branch_writes_exactly_one_audit_row(test_settings: Settings) -> None:
    settings = test_settings.model_copy(update={"login_max_failures": 3})
    async with build_iam_app(router, settings=settings) as h:
        alice = await h.create_user("alice", password=PASSWORD, display_name="爱丽丝")
        bob = await h.create_user("bob", password=PASSWORD, display_name="鲍勃")
        await h.store.update_user(bob.id, {"status": UserStatus.DISABLED})
        carol = await h.create_user("carol", password=PASSWORD, display_name="卡罗尔")
        await h.store.update_user(
            carol.id, {"locked_until": datetime.now(UTC) + timedelta(minutes=5)}
        )
        client = h.client()

        async def attempt(username: str, password: str) -> AuditLogTable:
            # 同事务和独立事务的审计分开存：分别取这次新增的
            seen, seen_detached = len(h.audit.rows), len(h.audit.detached_rows)
            await post_login(client, username, password)
            rows = [*h.audit.rows[seen:], *h.audit.detached_rows[seen_detached:]]
            assert len(rows) == 1, [row.error_code for row in rows]
            assert (rows[0].action, rows[0].category) == ("auth.login", "auth")
            assert rows[0].ip == TEST_CLIENT_IP
            return rows[0]

        def actor(row: AuditLogTable) -> tuple[object, ...]:
            return row.actor_type, row.actor_id, row.actor_name

        def outcome(row: AuditLogTable) -> tuple[object, ...]:
            return row.outcome, row.error_code

        unknown = await attempt("  Nobody ", WRONG_PASSWORD)
        assert outcome(unknown) == ("failure", "INVALID_CREDENTIALS")
        assert actor(unknown) == ("anonymous", None, None)
        assert unknown.summary == {"username": "nobody"}
        assert unknown.resource_id is None

        # 不符合用户名规则的输入（超长、含空格）只记格式不符和长度
        too_long = await attempt("N" * 100, WRONG_PASSWORD)
        assert too_long.summary == {"username_valid": False, "length": 100}

        wrong = await attempt("alice", WRONG_PASSWORD)
        assert outcome(wrong) == ("failure", "INVALID_CREDENTIALS")
        assert actor(wrong) == ("user", alice.id, "爱丽丝")
        assert (wrong.resource_type, wrong.resource_id, wrong.resource_name) == (
            "user",
            alice.id,
            "爱丽丝",
        )
        assert wrong.summary == {"username": "alice", "failed_attempts": 1, "locked": False}

        locked = await attempt("carol", PASSWORD)
        assert (outcome(locked), actor(locked)) == (
            ("failure", "ACCOUNT_LOCKED"),
            ("user", carol.id, "卡罗尔"),
        )

        disabled = await attempt("bob", PASSWORD)
        assert (outcome(disabled), actor(disabled)) == (
            ("failure", "ACCOUNT_DISABLED"),
            ("user", bob.id, "鲍勃"),
        )

        success = await attempt("alice", PASSWORD)
        assert (outcome(success), actor(success)) == (
            ("success", None),
            ("user", alice.id, "爱丽丝"),
        )
        assert success.summary == {"username": "alice", "rehashed": False}

        for _ in range(2):
            await attempt("alice", WRONG_PASSWORD)
        lockout = await attempt("alice", WRONG_PASSWORD)
        assert lockout.summary == {"username": "alice", "failed_attempts": 3, "locked": True}

        await drain_login_bucket(h)
        throttled = await attempt("Alice", PASSWORD)
        assert outcome(throttled) == ("failure", "TOO_MANY_ATTEMPTS")
        assert actor(throttled) == ("anonymous", None, None)
        assert throttled.summary == {"username": "alice"}


async def test_audit_rows_never_contain_passwords_tokens_or_hashes(
    test_settings: Settings,
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        user = await h.create_user("alice", password=PASSWORD, must_change_password=True)
        client = h.client()
        await post_login(client, "nobody", WRONG_PASSWORD)
        await post_login(client, "alice", WRONG_PASSWORD)
        [first] = session_cookies(await post_login(client, "alice", PASSWORD))
        await client.post(
            PASSWORD_URL, json={"current_password": WRONG_PASSWORD, "new_password": NEW_PASSWORD}
        )
        await client.post(
            PASSWORD_URL, json={"current_password": PASSWORD, "new_password": TOO_SHORT}
        )
        changed = await client.post(
            PASSWORD_URL, json={"current_password": PASSWORD, "new_password": NEW_PASSWORD}
        )
        [second] = session_cookies(changed)
        await client.post(LOGOUT_URL)
        current = await h.store.get_user(user.id)
        assert current is not None and current.password_hash is not None
        assert user.password_hash is not None

        rows = h.audit.all_rows()
        assert [(row.action, row.outcome) for row in rows] == [
            ("auth.login", "failure"),
            ("auth.login", "failure"),
            ("auth.login", "success"),
            ("auth.password.change", "failure"),
            ("auth.password.change", "failure"),
            ("auth.password.change", "success"),
            ("auth.logout", "success"),
        ]
        text = audit_text(rows)
        secrets = [
            PASSWORD,
            WRONG_PASSWORD,
            NEW_PASSWORD,
            TOO_SHORT,
            first.value,
            second.value,
            session_id_for_token(first.value),
            session_id_for_token(second.value),
            user.password_hash,
            current.password_hash,
        ]
        leaked = [secret for secret in secrets if secret in text]
        assert leaked == []


async def test_a_password_typed_into_the_username_box_is_not_audited(
    test_settings: Settings,
) -> None:
    async with build_iam_app(router, settings=test_settings) as h:
        await h.create_user("alice", password=PASSWORD)
        client = h.client()
        await post_login(client, PASSWORD, PASSWORD)
        await post_login(client, f"alice{PASSWORD}", PASSWORD)
        rows = h.audit.all_rows()
        assert [row.summary for row in rows] == [
            {"username_valid": False, "length": len(PASSWORD)},
            {"username_valid": False, "length": len(f"alice{PASSWORD}")},
        ]
        assert PASSWORD not in audit_text(rows)
