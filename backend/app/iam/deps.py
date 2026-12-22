"""IAM 的 FastAPI 依赖：按请求装配存储、当前登录人与功能权限守卫。

安全约定：
- 身份只来自会话 Cookie。内部绕过开关不能做成路由或依赖参数（FastAPI 会把它当查询参数绑定，
  见 Open WebUI CVE-2026-45365），确有需要放在 request.state。
- 权限相关的异常一律按拒绝处理（fail closed）。
- 守卫依赖登记在 _GUARDS 里。路由覆盖测试据此检查：每个 /api/ 接口要么有守卫，
  要么登记在 PUBLIC_API_ROUTES 里。

测试里用 app.dependency_overrides 替换 get_iam_store / get_session_store / get_audit_sink，
不需要数据库和 Redis。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Annotated, Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import (
    ActorType,
    AuditActor,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    SqlAuditSink,
    audit_actor_var,
)
from app.core.config import Settings
from app.core.logging import actor_id_var
from app.core.request_context import client_ip, user_agent
from app.core.route_paths import route_template
from app.iam.errors import forbidden, password_change_required, unauthenticated, uninitialized
from app.iam.permissions import PERMISSION_CODES
from app.iam.ports import IamStore, SessionStore
from app.iam.principal import Principal, StorePrincipalLoader

# 不需要登录的 /api/ 接口（方法, 路由模板）。新增公开接口必须登记在这里并说明理由。
PUBLIC_API_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/auth/v1/login"),  # 登录本身
        ("POST", "/api/auth/v1/logout"),  # 会话已失效时也要能清 Cookie
    }
)

_GUARDS: dict[Callable[..., Any], str] = {}


def register_guard[F: Callable[..., Any]](fn: F, label: str) -> F:
    """登记一个守卫依赖（资源守卫等其他模块的守卫也用它登记）。"""
    _GUARDS[fn] = label
    return fn


def guard_label(fn: Callable[..., Any]) -> str | None:
    """依赖是否为 IAM 守卫；是则返回标签，如 'authenticated'、'permission:iam.user.read'。"""
    return _GUARDS.get(fn)


# ---------------------------------------------------------------- 按请求装配


def app_settings(request: Request) -> Settings:
    settings = getattr(request.app.state, "settings", None)
    if not isinstance(settings, Settings):
        raise uninitialized("配置未加载")
    return settings


async def open_request_session(request: Request) -> AsyncIterator[AsyncSession]:
    """请求级事务：接口函数正常返回后提交、抛错回滚，均在响应发出之前完成。"""
    db = getattr(request.app.state, "db", None)
    if db is None:
        raise uninitialized("数据库会话工厂未就绪")
    async with db.session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


DbSessionDep = Annotated[AsyncSession, Depends(open_request_session, scope="function")]


async def get_iam_store(request: Request, session: DbSessionDep) -> IamStore:
    factory = getattr(request.app.state, "iam_store_factory", None)
    if factory is None:
        raise uninitialized("IAM 存储未注册")
    store: IamStore = factory(session)
    return store


IamStoreDep = Annotated[IamStore, Depends(get_iam_store)]


async def get_session_store(request: Request) -> SessionStore:
    store: SessionStore | None = getattr(request.app.state, "iam_sessions", None)
    if store is None:
        raise uninitialized("会话存储未就绪")
    return store


SessionStoreDep = Annotated[SessionStore, Depends(get_session_store)]


async def get_audit_sink(request: Request, session: DbSessionDep) -> AuditSink:
    db = getattr(request.app.state, "db", None)
    redis_mgr = getattr(request.app.state, "redis", None)
    return SqlAuditSink(
        session,
        session_factory=db.session_factory if db is not None else None,
        redis=redis_mgr.client if redis_mgr is not None else None,
    )


AuditSinkDep = Annotated[AuditSink, Depends(get_audit_sink)]


# ---------------------------------------------------------------- 当前登录人


async def resolve_principal(
    request: Request, sessions: SessionStoreDep, store: IamStoreDep
) -> Principal:
    """校验会话并装配当前登录人；允许「待修改初始密码」状态（只给 me / 改密 / 退出用）。"""
    cached = getattr(request.state, "principal", None)
    if isinstance(cached, Principal):
        return cached
    token = request.cookies.get(app_settings(request).resolved_session_cookie_name())
    if not token:
        raise unauthenticated()
    record = await sessions.resolve_session(token)
    if record is None:
        raise unauthenticated("登录已过期，请重新登录")
    principal = await StorePrincipalLoader(store).load_principal(
        record.user_id,
        session_id=record.session_id,
        client_ip=client_ip(request),
        user_agent=user_agent(request),
    )
    if principal is None:
        await sessions.revoke_user_sessions(record.user_id)
        raise unauthenticated("登录已失效，请重新登录")
    request.state.principal = principal
    actor_id_var.set(principal.user_id)
    audit_actor_var.set(
        AuditActor(
            actor_id=principal.user_id,
            actor_type=ActorType.USER,
            actor_name=principal.display_name,
            ip=principal.client_ip,
            user_agent=principal.user_agent,
        )
    )
    return principal


PendingPrincipalDep = Annotated[Principal, Depends(resolve_principal)]


async def current_principal(principal: PendingPrincipalDep) -> Principal:
    if principal.must_change_password:
        raise password_change_required()
    return principal


PrincipalDep = Annotated[Principal, Depends(current_principal)]

register_guard(resolve_principal, "authenticated:pending")
register_guard(current_principal, "authenticated")


# ---------------------------------------------------------------- 守卫


async def record_denial(
    request: Request,
    audit: AuditSink,
    principal: Principal,
    *,
    error_code: str,
    summary: Mapping[str, Any] | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    resource_name: str | None = None,
) -> None:
    """记录一次被拒绝的访问。

    同一用户、同一接口（有资源时再加同一资源）每分钟一条。资源字段写进审计行的资源列，
    按资源筛审计、资源详情页的操作记录才查得到这条拒绝。
    """
    path = route_template(request.scope) or request.url.path
    throttle_key = f"{principal.user_id}:{request.method}:{path}"
    if resource_id is not None:
        throttle_key = f"{throttle_key}:{resource_type}:{resource_id}"
    await audit.record_denied(
        AuditEvent(
            action="authz.denied",
            category="authz",
            outcome=AuditOutcome.DENIED,
            error_code=error_code,
            resource_type=resource_type,
            resource_id=resource_id,
            resource_name=resource_name,
            summary={"method": request.method, "path": path, **(summary or {})},
        ),
        throttle_key=throttle_key,
    )


def require_permission(code: str) -> Callable[..., Awaitable[Principal]]:
    """功能权限守卫：持有权限码（或为超级管理员）才放行，返回当前登录人。"""
    if code not in PERMISSION_CODES:
        raise ValueError(f"未知权限码: {code}")

    async def _guard(request: Request, principal: PrincipalDep, audit: AuditSinkDep) -> Principal:
        if principal.has(code):
            return principal
        await record_denial(
            request, audit, principal, error_code="PERMISSION_DENIED", summary={"permission": code}
        )
        raise forbidden()

    return register_guard(_guard, f"permission:{code}")


async def require_super_admin(
    request: Request, principal: PrincipalDep, audit: AuditSinkDep
) -> Principal:
    if principal.is_super_admin:
        return principal
    await record_denial(request, audit, principal, error_code="SUPER_ADMIN_ONLY")
    raise forbidden(code="SUPER_ADMIN_ONLY", title="只有超级管理员可以执行此操作")


register_guard(require_super_admin, "super_admin")
