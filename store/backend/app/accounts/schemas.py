"""账号接口的请求和响应（docs/design/store-v1.md 4.2、4.9）。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from app.enums import AccountKind, ActiveStatus, LinkPurpose, MemberRole, StaffRole
from app.schemas import (
    DisplayName,
    Email,
    GivenPassword,
    NewPassword,
    PublisherRef,
    TotpCode,
)


class LoginRequest(BaseModel):
    """第一次不带 totp_code；返回 401 TOTP_REQUIRED 时，让用户填验证码再提交一次。"""

    email: Email
    password: GivenPassword
    totp_code: TotpCode | None = None


class MyPublisherOut(PublisherRef):
    status: ActiveStatus
    role: MemberRole


class MeOut(BaseModel):
    id: str
    email: str
    display_name: str
    kind: AccountKind
    staff_role: StaffRole | None
    totp_enabled: bool
    publisher: MyPublisherOut | None = Field(description="发布者账号所属的发布者，被移除后为空")


class TotpStartRequest(BaseModel):
    """绑定、换绑都要再输一次密码；已经绑定的还要当前的验证码。"""

    password: GivenPassword
    totp_code: TotpCode | None = None


class TotpSecretOut(BaseModel):
    secret: str = Field(description="手动输入用的 Base32 密钥")
    otpauth_uri: str = Field(description="otpauth:// 地址，页面据此生成二维码")


class TotpConfirmRequest(BaseModel):
    totp_code: TotpCode


class LinkTotp(StrEnum):
    """打开设置密码的链接时，TOTP 要做什么。"""

    NONE = "none"
    SETUP = "setup"
    VERIFY = "verify"


class AccountLinkOut(BaseModel):
    email: str
    display_name: str
    purpose: LinkPurpose
    totp: LinkTotp = Field(
        description="setup：要绑定新的验证器，仓库人员第一次绑定或者重新绑定；verify：绑定过，要填验证码"
    )
    expires_at: datetime


class AccountLinkAccept(BaseModel):
    password: NewPassword
    totp_code: TotpCode | None = None


class InvitationInfoOut(BaseModel):
    publisher: PublisherRef
    email: str
    role: MemberRole
    expires_at: datetime


class InvitationAccept(BaseModel):
    display_name: DisplayName
    password: NewPassword


class AccountOut(BaseModel):
    """管理员看的账号列表。"""

    id: str
    email: str
    display_name: str
    kind: AccountKind
    staff_role: StaffRole | None
    status: ActiveStatus
    totp_enabled: bool
    publisher: MyPublisherOut | None
    created_at: datetime
