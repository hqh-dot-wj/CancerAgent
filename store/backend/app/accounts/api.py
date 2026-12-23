"""登录、两步验证、一次性链接和账号管理的接口（docs/design/store-v1.md 4.2、4.9）。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request, Response, status

from app.accounts import links, management, two_factor
from app.accounts.cookies import clear_session_cookie, set_session_cookie
from app.accounts.deps import Account, AdminAccount
from app.accounts.invitations import join_publisher, read_invitation
from app.accounts.login import LoginContext, me_out, sign_in, sign_out
from app.accounts.schemas import (
    AccountLinkAccept,
    AccountLinkOut,
    AccountOut,
    InvitationAccept,
    InvitationInfoOut,
    LoginRequest,
    MeOut,
    TotpConfirmRequest,
    TotpSecretOut,
    TotpStartRequest,
)
from app.deps import FactoryDep, SessionDep, SettingsDep, client_ip
from app.enums import AccountKind, ActiveStatus
from app.pagination import DEFAULT_LIMIT, CursorPage, PageCursor, PageLimit

router = APIRouter(tags=["accounts"])


@router.post("/auth/login")
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    *,
    factory: FactoryDep,
    settings: SettingsDep,
) -> MeOut:
    ctx = LoginContext(factory=factory, settings=settings, ip=client_ip(request))
    old_token = request.cookies.get(settings.session_cookie_name)
    signed_in = await sign_in(ctx, body, old_token=old_token)
    set_session_cookie(response, settings, signed_in.token)
    return signed_in.me


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    *,
    session: SessionDep,
    settings: SettingsDep,
) -> None:
    await sign_out(session, request.cookies.get(settings.session_cookie_name))
    clear_session_cookie(response, settings)


@router.get("/me")
async def get_me(*, account: Account) -> MeOut:
    return me_out(account)


@router.post("/auth/totp")
async def start_totp(
    body: TotpStartRequest,
    *,
    account: Account,
    session: SessionDep,
    factory: FactoryDep,
    settings: SettingsDep,
) -> TotpSecretOut:
    """绑定或者换绑两步验证：生成新的密钥，确认之前旧的继续有效。"""
    return await two_factor.start(session, factory, account, body=body, settings=settings)


@router.post("/auth/totp/confirm", status_code=status.HTTP_204_NO_CONTENT)
async def confirm_totp(
    body: TotpConfirmRequest,
    *,
    account: Account,
    session: SessionDep,
    factory: FactoryDep,
    settings: SettingsDep,
) -> None:
    await two_factor.confirm(session, factory, account, code=body.totp_code, settings=settings)


@router.get("/account-links/{token}")
async def get_account_link(token: str, *, session: SessionDep) -> AccountLinkOut:
    """设置密码、重置密码的链接；用过、过期、不存在一律 404 LINK_INVALID。"""
    return await links.read_link(session, token)


@router.post("/account-links/{token}/totp")
async def start_link_totp(
    token: str,
    request: Request,
    *,
    session: SessionDep,
    factory: FactoryDep,
    settings: SettingsDep,
) -> TotpSecretOut:
    """AccountLinkOut.totp 是 setup 时先调这个，拿到密钥再提交密码。"""
    ip = client_ip(request)
    return await links.start_link_binding(session, factory, token, settings=settings, ip=ip)


@router.post("/account-links/{token}/accept", status_code=status.HTTP_204_NO_CONTENT)
async def accept_account_link(
    token: str,
    body: AccountLinkAccept,
    request: Request,
    *,
    session: SessionDep,
    factory: FactoryDep,
    settings: SettingsDep,
) -> None:
    ip = client_ip(request)
    await links.redeem_link(session, factory, token, body=body, settings=settings, ip=ip)


@router.get("/invitations/{token}")
async def get_invitation(token: str, *, session: SessionDep) -> InvitationInfoOut:
    return await read_invitation(session, token)


@router.post("/invitations/{token}/accept", status_code=status.HTTP_204_NO_CONTENT)
async def accept_invitation(
    token: str,
    body: InvitationAccept,
    request: Request,
    *,
    session: SessionDep,
    factory: FactoryDep,
) -> None:
    await join_publisher(session, factory, token, body=body, ip=client_ip(request))


@router.get("/admin/accounts")
async def list_accounts(
    *,
    admin: AdminAccount,
    session: SessionDep,
    q: Annotated[str | None, Query(max_length=100, description="邮箱或显示名")] = None,
    kind: AccountKind | None = None,
    account_status: Annotated[ActiveStatus | None, Query(alias="status")] = None,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_LIMIT,
) -> CursorPage[AccountOut]:
    where = management.AccountFilter(q=q, kind=kind, status=account_status)
    return await management.list_page(session, where, cursor=cursor, limit=limit)


@router.post("/admin/accounts/{account_id}/disable")
async def disable_account(
    account_id: str,
    *,
    admin: AdminAccount,
    session: SessionDep,
    factory: FactoryDep,
) -> AccountOut:
    return await management.disable(session, factory, admin, account_id)


@router.post("/admin/accounts/{account_id}/enable")
async def enable_account(
    account_id: str,
    *,
    admin: AdminAccount,
    session: SessionDep,
) -> AccountOut:
    return await management.enable(session, admin, account_id)
