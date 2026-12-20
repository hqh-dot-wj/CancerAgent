"""登录认证接口 /api/auth/v1（设计 3.1、3.3、3.6、5.1）。

- login、logout 是公开接口（已登记在 deps.PUBLIC_API_ROUTES）；me、password 允许待改密状态。
- 登录与改密的失败分支 return problem 响应而不是 raise：请求事务照常提交，失败次数与审计落库。
- 会话 Cookie：HttpOnly、SameSite=Strict、Path=/、不设 Domain、Max-Age 为会话绝对有效期；
  Secure 时名称带 __Host- 前缀。退出时用同样的属性、Max-Age=0 清除。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from app.core.config import Settings
from app.core.errors import AppError, problem_response
from app.core.redis import TokenBucketLimiter
from app.core.request_context import client_ip, user_agent
from app.iam.auth_limits import RateLimiter
from app.iam.auth_service import (
    AuthContext,
    ClientInfo,
    change_password,
    login,
    logout,
    me_for_principal,
)
from app.iam.deps import (
    AuditSinkDep,
    IamStoreDep,
    PendingPrincipalDep,
    SessionStoreDep,
    app_settings,
)
from app.iam.errors import uninitialized
from app.iam.schemas.auth import LoginIn, MeOut, PasswordChangeIn

COOKIE_PATH = "/"

router = APIRouter(prefix="/api/auth/v1", tags=["auth"])


# ---------------------------------------------------------------- 依赖


async def get_rate_limiter(request: Request) -> RateLimiter:
    """生产里是 app.state.redis（RedisManager）上的令牌桶。"""
    limiter = getattr(getattr(request.app.state, "redis", None), "limiter", None)
    if not isinstance(limiter, TokenBucketLimiter):
        raise uninitialized("限流器未就绪")
    return limiter


async def get_auth_context(
    *,
    request: Request,
    store: IamStoreDep,
    sessions: SessionStoreDep,
    audit: AuditSinkDep,
) -> AuthContext:
    return AuthContext(
        store=store,
        sessions=sessions,
        audit=audit,
        settings=app_settings(request),
        client=ClientInfo(ip=client_ip(request), user_agent=user_agent(request)),
    )


LimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]
AuthContextDep = Annotated[AuthContext, Depends(get_auth_context)]


# ---------------------------------------------------------------- Cookie


def session_token(request: Request, settings: Settings) -> str | None:
    return request.cookies.get(settings.resolved_session_cookie_name()) or None


def set_session_cookie(response: Response, settings: Settings, token: str) -> None:
    _write_session_cookie(response, settings, token, max_age=settings.session_ttl_seconds)


def clear_session_cookie(response: Response, settings: Settings) -> None:
    _write_session_cookie(response, settings, "", max_age=0)


def _write_session_cookie(
    response: Response, settings: Settings, value: str, *, max_age: int
) -> None:
    # 不传 domain：只发回签发它的主机，子域拿不到
    response.set_cookie(
        key=settings.resolved_session_cookie_name(),
        value=value,
        max_age=max_age,
        path=COOKIE_PATH,
        secure=settings.session_cookie_is_secure(),
        httponly=True,
        samesite="strict",
    )


# ---------------------------------------------------------------- 接口


@router.post("/login", response_model=MeOut)
async def login_endpoint(
    *,
    request: Request,
    response: Response,
    body: LoginIn,
    ctx: AuthContextDep,
    limiter: LimiterDep,
) -> MeOut | JSONResponse:
    """账号密码登录：成功时作废请求里带来的旧会话，下发新会话 Cookie，返回当前用户信息。"""
    result = await login(
        ctx,
        limiter,
        username=body.username,
        password=body.password,
        old_token=session_token(request, ctx.settings),
    )
    if isinstance(result, AppError):
        return problem_response(request, result)
    set_session_cookie(response, ctx.settings, result.token)
    return result.me


@router.post("/logout", status_code=HTTPStatus.NO_CONTENT, response_class=Response)
async def logout_endpoint(*, request: Request, ctx: AuthContextDep) -> Response:
    """退出登录：会话有效就吊销；没有或已失效也返回 204。总是清除 Cookie。"""
    await logout(ctx, session_token(request, ctx.settings))
    response = Response(status_code=HTTPStatus.NO_CONTENT)
    clear_session_cookie(response, ctx.settings)
    return response


@router.get("/me", response_model=MeOut)
async def me_endpoint(
    *, request: Request, principal: PendingPrincipalDep, store: IamStoreDep
) -> MeOut:
    """当前登录人与有效权限；待改密状态也能访问（前端据此跳改密页）。"""
    return await me_for_principal(store, principal, app_settings(request))


@router.post("/password", status_code=HTTPStatus.NO_CONTENT, response_class=Response)
async def change_password_endpoint(
    *,
    request: Request,
    body: PasswordChangeIn,
    principal: PendingPrincipalDep,
    ctx: AuthContextDep,
    limiter: LimiterDep,
) -> Response:
    """修改自己的密码：成功后该用户其他会话全部下线，当前浏览器换发新 Cookie。"""
    result = await change_password(
        ctx,
        limiter,
        principal,
        current_password=body.current_password,
        new_password=body.new_password,
    )
    if isinstance(result, AppError):
        return problem_response(request, result)
    response = Response(status_code=HTTPStatus.NO_CONTENT)
    set_session_cookie(response, ctx.settings, result)
    return response
