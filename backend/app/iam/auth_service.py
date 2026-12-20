"""登录认证业务（设计 3.1、3.6）：登录、退出、当前用户信息、改密。

接口层 app/iam/api/auth.py 只管 Cookie 和响应，这里不碰 Request / Response。

- 登录与改密的失败分支返回 AppError 而不是抛出：接口层把它渲染成 problem 响应，请求事务照常提交，
  失败次数、锁定状态和审计行随之落库。
- 「用户不存在」与「密码错误」返回同一个错误（状态码、code、title 都相同）；不存在时也做一次
  假校验拉平耗时，不能据此探测账号是否存在。只有密码正确时才暴露「已停用」。
- 先占名额再校验密码：每次尝试先由存储原子地按一次失败计入（锁定期内则拒绝、不校验），
  每个锁定周期最多真正校验 login_max_failures 次密码，并发爆破也一样；密码正确时清零。
- 登录按来源 IP 限流只计失败、改密按用户先扣再校验，规则与理由见 app.iam.auth_limits。
- 被限流的请求按 IP、锁定期内的请求按账号（改密按用户）每分钟只记一条审计：
  每个 429 都写一行审计等于把压力转给数据库。
- 审计摘要只放用户名、次数、是否锁定这类信息，绝不放密码、令牌、哈希。
"""

from __future__ import annotations

import dataclasses
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any

from app.core.audit import ActorType, AuditActor, AuditEvent, AuditOutcome, AuditSink
from app.core.config import Settings
from app.core.errors import AppError
from app.iam.auth_limits import (
    RateLimiter,
    consume_change_attempt,
    count_login_failure,
    login_budget_left,
)
from app.iam.errors import bad_request, forbidden, too_many_attempts, unauthenticated
from app.iam.passwords import (
    MAX_PASSWORD_LENGTH,
    dummy_verify,
    hash_password,
    needs_rehash,
    password_policy_violation,
    verify_password,
)
from app.iam.permissions import PERMISSION_CODES
from app.iam.ports import (
    IamStore,
    LoginLocked,
    LoginReserved,
    SessionStore,
    UserPatch,
    UserRecord,
)
from app.iam.principal import Principal, load_effective_access
from app.iam.schemas.auth import MeOut, MeUserOut, PasswordPolicyOut
from app.iam.sessions import session_id_for_token
from app.iam.usernames import is_username, normalize_username

UNKNOWN_IP = "unknown"
INVALID_CREDENTIALS = "INVALID_CREDENTIALS"

AUTH_CATEGORY = "auth"
LOGIN_ACTION = "auth.login"
LOGOUT_ACTION = "auth.logout"
CHANGE_ACTION = "auth.password.change"
USER_RESOURCE = "user"
SAME_AS_CURRENT = "新密码不能与当前密码相同"


@dataclass(frozen=True, slots=True)
class ClientInfo:
    ip: str | None
    user_agent: str | None


@dataclass(frozen=True, slots=True)
class AuthContext:
    """一次请求里认证业务用到的依赖与请求来源。"""

    store: IamStore
    sessions: SessionStore
    audit: AuditSink
    settings: Settings
    client: ClientInfo


@dataclass(frozen=True, slots=True)
class LoginSuccess:
    me: MeOut
    token: str


# ---------------------------------------------------------------- 错误


def invalid_credentials() -> AppError:
    # 用户不存在与密码错误共用：响应必须逐字段相同
    return AppError(
        status_code=HTTPStatus.UNAUTHORIZED, code=INVALID_CREDENTIALS, title="账号或密码错误"
    )


def account_locked() -> AppError:
    return AppError(
        status_code=HTTPStatus.TOO_MANY_REQUESTS,
        code="ACCOUNT_LOCKED",
        title="账号已锁定，请稍后再试或联系管理员",
    )


def account_disabled() -> AppError:
    return forbidden(code="ACCOUNT_DISABLED", title="账号已停用，请联系管理员")


def invalid_current_password() -> AppError:
    return bad_request("INVALID_CURRENT_PASSWORD", "当前密码不正确")


def policy_violation(reason: str) -> AppError:
    return bad_request("PASSWORD_POLICY_VIOLATION", "新密码不符合要求", reason)


# ---------------------------------------------------------------- 当前用户


def attempted_username(name: str) -> dict[str, object]:
    """审计里记的「尝试的用户名」（name 已归一化）。

    符合用户名规则才原样记；不符合的多半是把密码误填进了用户名框，只记格式不符和长度。
    """
    if is_username(name):
        return {"username": name}
    return {"username_valid": False, "length": len(name)}


def me_out(
    user: UserRecord, *, permissions: Collection[str], is_super_admin: bool, settings: Settings
) -> MeOut:
    return MeOut(
        user=MeUserOut(
            id=user.id, username=user.username, display_name=user.display_name, email=user.email
        ),
        permissions=sorted(permissions),
        is_super_admin=is_super_admin,
        must_change_password=user.must_change_password,
        password_policy=PasswordPolicyOut(
            min_length=settings.password_min_length, max_length=MAX_PASSWORD_LENGTH
        ),
    )


async def build_me(store: IamStore, user: UserRecord, settings: Settings) -> MeOut:
    """登录成功时还没有 Principal，按存储重新算一次有效权限。"""
    access = await load_effective_access(store, user.id)
    permissions = PERMISSION_CODES if access.is_super_admin else access.permissions
    return me_out(
        user, permissions=permissions, is_super_admin=access.is_super_admin, settings=settings
    )


async def me_for_principal(store: IamStore, principal: Principal, settings: Settings) -> MeOut:
    user = await store.get_user(principal.user_id)
    if user is None:
        raise unauthenticated("登录已失效，请重新登录")
    return me_out(
        user,
        permissions=principal.effective_permissions(),
        is_super_admin=principal.is_super_admin,
        settings=settings,
    )


# ---------------------------------------------------------------- 登录与退出


async def login(
    ctx: AuthContext,
    limiter: RateLimiter,
    *,
    username: str,
    password: str,
    old_token: str | None,
) -> LoginSuccess | AppError:
    """顺序：限流 → 查用户 → 占名额 → 密码 → 停用 → 成功。old_token 是请求里带来的旧会话 Cookie。

    限流只计失败（见 app.iam.auth_limits）：开头只查看这个 IP 的失败桶还有没有余量，
    结果是「账号或密码错误」时才扣一个令牌；成功、停用、锁定都不扣。
    """
    name = normalize_username(username)
    attempted = attempted_username(name)
    ip = ctx.client.ip or UNKNOWN_IP
    if not await login_budget_left(limiter, ip):
        return await _failed(
            ctx,
            LOGIN_ACTION,
            too_many_attempts(),
            summary=attempted,
            throttle_key=f"{LOGIN_ACTION}:{ip}",
        )
    result = await _authenticate(ctx, name, password, attempted=attempted, old_token=old_token)
    if isinstance(result, AppError) and result.code == INVALID_CREDENTIALS:
        await count_login_failure(limiter, ip)
    return result


async def logout(ctx: AuthContext, token: str | None) -> bool:
    """吊销 Cookie 对应的会话；没有或已失效时什么都不做。返回是否吊销了会话。"""
    record = await ctx.sessions.resolve_session(token) if token else None
    if record is None:
        return False
    await ctx.sessions.revoke_session(record.session_id)
    user = await ctx.store.get_user(record.user_id)
    summary = {} if user is not None else {"user_id": record.user_id}
    await ctx.audit.record(_auth_event(ctx, LOGOUT_ACTION, user, summary=summary))
    return True


async def _authenticate(
    ctx: AuthContext,
    name: str,
    password: str,
    *,
    attempted: Mapping[str, Any],
    old_token: str | None,
) -> LoginSuccess | AppError:
    user = await ctx.store.get_user_by_username(name)
    if user is None or user.password_hash is None:
        return await _unknown_user(ctx, password, attempted)
    verified = await _verify_known_user(ctx, user, password, attempted=attempted)
    if isinstance(verified, AppError):
        return verified
    return await _complete_login(
        ctx, user, password_hash=verified, password=password, old_token=old_token
    )


async def _unknown_user(ctx: AuthContext, password: str, attempted: Mapping[str, Any]) -> AppError:
    """用户不存在：同样做一次假校验拉平耗时、同样的错误、匿名审计，不能据此探测账号。"""
    await dummy_verify(password)
    return await _failed(ctx, LOGIN_ACTION, invalid_credentials(), summary=attempted)


async def _verify_known_user(
    ctx: AuthContext, user: UserRecord, password: str, *, attempted: Mapping[str, Any]
) -> str | AppError:
    """占名额、密码、停用三道检查；全部通过返回校验通过的那份密码哈希。

    放行与否以占名额那一步（存储里原子完成）为准：没占到名额就不校验密码，猜对了也不给结果。
    密码和停用只看占名额时锁住的那一行，不用请求开头读到的 user：两次读之间改密、重置可能
    已经提交。登录事务从拿到行锁一直持有到提交，会话也在提交前建好；并发的改密、重置要
    UPDATE 同一行，必须等登录提交之后才能执行，之后它吊销全部会话时就会带上这个新会话。
    它们先改了这一行时，占名额要等它们提交，拿到的已是新哈希，旧密码校验不过。
    """
    named = {"username": user.username}
    reservation = await _reserve_attempt(ctx, user)
    if reservation is None:
        # 查到之后、占名额之前账号被删除：按用户不存在处理
        return await _unknown_user(ctx, password, attempted)
    if isinstance(reservation, LoginLocked):
        throttle = f"{LOGIN_ACTION}:locked:{user.id}"
        return await _failed(
            ctx, LOGIN_ACTION, account_locked(), user=user, summary=named, throttle_key=throttle
        )
    verified = await _verified_hash(reservation.password_hash, password)
    if verified is None:
        # 触发锁定的这一次也回「账号或密码错误」，之后的请求才回「账号已锁定」
        counted = {"failed_attempts": reservation.attempt, "locked": reservation.locks}
        return await _failed(
            ctx, LOGIN_ACTION, invalid_credentials(), user=user, summary={**named, **counted}
        )
    if not reservation.is_active:
        # 密码对说明不是在猜：和登录成功一样清掉预占的次数，免得停用账号用正确密码也被锁住
        await ctx.store.update_user(user.id, {"failed_login_count": 0, "locked_until": None})
        return await _failed(ctx, LOGIN_ACTION, account_disabled(), user=user, summary=named)
    return verified


async def _verified_hash(password_hash: str | None, password: str) -> str | None:
    """密码对得上就原样返回这份哈希。哈希为空时照样做一次假校验，按密码错误处理。"""
    if password_hash is None:
        await dummy_verify(password)
        return None
    return password_hash if await verify_password(password_hash, password) else None


async def _reserve_attempt(
    ctx: AuthContext, user: UserRecord
) -> LoginReserved | LoginLocked | None:
    """校验密码之前占一次尝试名额：先按一次失败计入，密码正确时由登录成功清零。

    请求开头读到的已在锁定期就直接判没占到名额，不拿行锁、不写库：受攻击时绝大多数请求走这里，
    不必在这一行上排队。这条快速路径只会因数据旧而多拒（例如并发的正确登录刚清了锁，
    等同这次请求早到了一点），不会多放；没锁定时一律以存储原子占名额的结果为准。
    """
    now = datetime.now(UTC)
    if user.is_locked(now):
        return LoginLocked()
    lockout = timedelta(seconds=ctx.settings.login_lockout_seconds)
    return await ctx.store.reserve_login_attempt(
        user.id, max_failures=ctx.settings.login_max_failures, now=now, locked_until=now + lockout
    )


async def _complete_login(
    ctx: AuthContext, user: UserRecord, *, password_hash: str, password: str, old_token: str | None
) -> LoginSuccess:
    patch: UserPatch = {
        "failed_login_count": 0,
        "locked_until": None,
        "last_login_at": datetime.now(UTC),
        "last_login_ip": ctx.client.ip,
    }
    rehashed = needs_rehash(password_hash)
    if rehashed:
        patch["password_hash"] = await hash_password(password)
    updated = await ctx.store.update_user(user.id, patch) or user
    if old_token:
        # 防会话固定：登录前带来的会话（不管是谁的）一律作废，只认这次新发的令牌
        await ctx.sessions.revoke_session(session_id_for_token(old_token))
    token, _ = await ctx.sessions.create_session(
        user.id, ip=ctx.client.ip, user_agent=ctx.client.user_agent
    )
    summary = {"username": updated.username, "rehashed": rehashed}
    await ctx.audit.record(_auth_event(ctx, LOGIN_ACTION, updated, summary=summary))
    return LoginSuccess(me=await build_me(ctx.store, updated, ctx.settings), token=token)


# ---------------------------------------------------------------- 改密


async def change_password(
    ctx: AuthContext,
    limiter: RateLimiter,
    principal: Principal,
    *,
    current_password: str,
    new_password: str,
) -> str | AppError:
    """成功返回当前浏览器的新会话令牌。

    每次尝试先扣限流令牌再校验当前密码：先校验再扣的话，桶空了猜对也照样能改。
    「与当前密码相同」放在当前密码校验通过之后判断，否则新密码字段就成了猜密码的旁路。
    """
    user = await ctx.store.get_user(principal.user_id)
    if user is None:
        raise unauthenticated("登录已失效，请重新登录")
    if not await consume_change_attempt(limiter, user.id):
        return await _failed(
            ctx,
            CHANGE_ACTION,
            too_many_attempts(),
            user=user,
            throttle_key=f"{CHANGE_ACTION}:{user.id}",
        )
    current_hash = user.password_hash or ""
    if not await verify_password(current_hash, current_password):
        return await _failed(ctx, CHANGE_ACTION, invalid_current_password(), user=user)
    reason = await _new_password_problem(ctx.settings, user, current_hash, new_password)
    if reason is not None:
        return await _failed(ctx, CHANGE_ACTION, policy_violation(reason), user=user)
    return await _apply_new_password(ctx, user, new_password)


async def _new_password_problem(
    settings: Settings, user: UserRecord, current_hash: str, new_password: str
) -> str | None:
    reason = password_policy_violation(
        new_password, username=user.username, min_length=settings.password_min_length
    )
    if reason is None and await verify_password(current_hash, new_password):
        return SAME_AS_CURRENT
    return reason


async def _apply_new_password(ctx: AuthContext, user: UserRecord, new_password: str) -> str:
    """换哈希、清除强制改密，吊销该用户全部会话后为当前浏览器建新会话。"""
    await ctx.store.update_user(
        user.id,
        {
            "password_hash": await hash_password(new_password),
            "must_change_password": False,
            "password_changed_at": datetime.now(UTC),
        },
    )
    revoked = await ctx.sessions.revoke_user_sessions(user.id)
    token, _ = await ctx.sessions.create_session(
        user.id, ip=ctx.client.ip, user_agent=ctx.client.user_agent
    )
    summary = {"required": user.must_change_password, "revoked_sessions": revoked}
    await ctx.audit.record(_auth_event(ctx, CHANGE_ACTION, user, summary=summary))
    return token


# ---------------------------------------------------------------- 公共


async def _failed(
    ctx: AuthContext,
    action: str,
    error: AppError,
    *,
    user: UserRecord | None = None,
    summary: Mapping[str, Any] | None = None,
    throttle_key: str | None = None,
) -> AppError:
    """记一条失败审计并原样返回错误；给了 throttle_key 时同一个键每分钟最多记一条。"""
    event = _auth_event(ctx, action, user, error=error, summary=summary)
    if throttle_key is None:
        await ctx.audit.record(event)
    else:
        await ctx.audit.record_denied(event, throttle_key=throttle_key)
    return error


def _auth_event(
    ctx: AuthContext,
    action: str,
    user: UserRecord | None,
    *,
    error: AppError | None = None,
    summary: Mapping[str, Any] | None = None,
) -> AuditEvent:
    """登录接口不经过 resolve_principal，操作人显式给出：已知用户是他本人，否则为匿名。"""
    event = AuditEvent(
        action=action,
        category=AUTH_CATEGORY,
        outcome=AuditOutcome.SUCCESS if error is None else AuditOutcome.FAILURE,
        error_code=None if error is None else error.code,
        summary=dict(summary or {}),
        actor=_actor(ctx.client, user),
    )
    if user is None:
        return event
    return dataclasses.replace(
        event, resource_type=USER_RESOURCE, resource_id=user.id, resource_name=user.display_name
    )


def _actor(client: ClientInfo, user: UserRecord | None) -> AuditActor:
    if user is None:
        return AuditActor(
            actor_id=None,
            actor_type=ActorType.ANONYMOUS,
            ip=client.ip,
            user_agent=client.user_agent,
        )
    return AuditActor(
        actor_id=user.id,
        actor_type=ActorType.USER,
        actor_name=user.display_name,
        ip=client.ip,
        user_agent=client.user_agent,
    )
