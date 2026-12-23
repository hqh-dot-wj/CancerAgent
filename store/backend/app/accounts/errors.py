"""账号模块的错误。同一个错误码在哪个接口都是同一个状态码；标题直接给用户看。"""

from __future__ import annotations

from app.errors import (
    StoreError,
    conflict,
    forbidden,
    not_found,
    too_many_requests,
    unauthorized,
)

# 密码对了，只差验证码：不算登录失败，不进审计
TOTP_REQUIRED = "TOTP_REQUIRED"


def unauthenticated() -> StoreError:
    return unauthorized("UNAUTHENTICATED", "请先登录")


def login_failed() -> StoreError:
    """邮箱不存在、密码不对、锁定、停用都用这一个：不能从登录接口看出账号存在与否。"""
    return unauthorized("LOGIN_FAILED", "邮箱或密码不正确")


def login_rate_limited() -> StoreError:
    return too_many_requests("LOGIN_RATE_LIMITED", "登录失败的次数太多，请稍后再试")


def login_locked() -> StoreError:
    """给已经登录、或者拿着重置链接的人看，不用瞒着锁定。"""
    return too_many_requests("LOGIN_LOCKED", "密码或验证码输错的次数太多，请稍后再试")


def password_invalid() -> StoreError:
    return unauthorized("PASSWORD_INVALID", "密码不正确")


def totp_required() -> StoreError:
    return unauthorized(TOTP_REQUIRED, "请输入两步验证的验证码")


def totp_invalid() -> StoreError:
    return unauthorized("TOTP_INVALID", "验证码不正确")


def totp_setup_required() -> StoreError:
    return forbidden("TOTP_SETUP_REQUIRED", "请先打开设置密码的链接，绑定两步验证")


def totp_setup_not_started() -> StoreError:
    return conflict("TOTP_SETUP_NOT_STARTED", "请先生成两步验证的密钥")


def totp_setup_not_allowed() -> StoreError:
    return conflict("TOTP_SETUP_NOT_ALLOWED", "这个链接不能用来绑定两步验证")


def link_invalid() -> StoreError:
    """不存在、过期、用过都用这一个。"""
    return not_found("LINK_INVALID", "链接无效或者已经过期")


def email_taken() -> StoreError:
    return conflict("EMAIL_TAKEN", "这个邮箱已经有账号了")


def account_not_found() -> StoreError:
    return not_found("ACCOUNT_NOT_FOUND", "账号不存在")


def cannot_disable_self() -> StoreError:
    return conflict("CANNOT_DISABLE_SELF", "不能停用自己的账号")


def last_admin() -> StoreError:
    return conflict("LAST_ADMIN", "不能停用最后一个仓库管理员")
