"""发布者模块的错误。同一个错误码在哪个接口都是同一个状态码；标题直接给用户看。"""

from __future__ import annotations

from app.errors import StoreError, bad_request, conflict, forbidden, not_found


def publisher_not_found() -> StoreError:
    """和守卫里的一样：别人的发布者和不存在的分不出来。"""
    return not_found("PUBLISHER_NOT_FOUND", "发布者不存在")


def publisher_exists() -> StoreError:
    return conflict("PUBLISHER_EXISTS", "这个名称已经被占用了")


def publisher_disabled() -> StoreError:
    return forbidden("PUBLISHER_DISABLED", "发布者已停用")


def only_owner_invitable() -> StoreError:
    return forbidden("PERMISSION_DENIED", "仓库管理员只能邀请负责人")


def member_not_found() -> StoreError:
    return not_found("MEMBER_NOT_FOUND", "成员不存在")


def last_owner() -> StoreError:
    return conflict("LAST_OWNER", "不能移除最后一个负责人")


def invitation_not_found() -> StoreError:
    return not_found("INVITATION_NOT_FOUND", "邀请不存在，或者已经接受了")


def namespace_invalid() -> StoreError:
    return bad_request(
        "NAMESPACE_INVALID",
        "命名空间的格式不对",
        "要写成反过来的域名，如 com.example；2–8 段，只能用小写字母、数字和连字符",
    )


def namespace_reserved() -> StoreError:
    return forbidden("NAMESPACE_RESERVED", "这个命名空间是保留的，只能由仓库管理员分配")


def namespace_taken() -> StoreError:
    return conflict("NAMESPACE_TAKEN", "这个命名空间已经属于别的发布者")


def namespace_not_found() -> StoreError:
    return not_found("NAMESPACE_NOT_FOUND", "命名空间不存在")


def namespace_claim_expired() -> StoreError:
    """过期没验证，或者被收回了：都要重新申领，拿新的令牌。"""
    return conflict("NAMESPACE_CLAIM_EXPIRED", "申领已经失效，请重新申领")
