"""IAM 统一错误：RFC 9457 problem 的 code 与中文标题。

前端按 code 判断分支（如 PASSWORD_CHANGE_REQUIRED 跳改密页），展示 detail 或 title。
"""

from __future__ import annotations

from collections.abc import Collection
from http import HTTPStatus

from app.core.errors import AppError


def unauthenticated(title: str = "请先登录") -> AppError:
    return AppError(status_code=HTTPStatus.UNAUTHORIZED, code="UNAUTHENTICATED", title=title)


def forbidden(
    code: str = "PERMISSION_DENIED",
    title: str = "没有权限执行此操作",
    detail: str | None = None,
) -> AppError:
    return AppError(status_code=HTTPStatus.FORBIDDEN, code=code, title=title, detail=detail)


def not_found(code: str = "NOT_FOUND", title: str = "资源不存在") -> AppError:
    return AppError(status_code=HTTPStatus.NOT_FOUND, code=code, title=title)


def groups_not_found(group_ids: Collection[str] = ()) -> AppError:
    """部门不存在一律 404：路径上的与请求体里引用的（上级部门、用户的部门、绑定对象）都一样。"""
    detail = f"不存在的部门：{'、'.join(sorted(group_ids))}" if group_ids else None
    return AppError(
        status_code=HTTPStatus.NOT_FOUND, code="GROUP_NOT_FOUND", title="部门不存在", detail=detail
    )


def conflict(code: str, title: str, detail: str | None = None) -> AppError:
    return AppError(status_code=HTTPStatus.CONFLICT, code=code, title=title, detail=detail)


def bad_request(code: str, title: str, detail: str | None = None) -> AppError:
    return AppError(status_code=HTTPStatus.BAD_REQUEST, code=code, title=title, detail=detail)


def too_many_attempts(title: str = "尝试次数过多，请稍后再试") -> AppError:
    return AppError(status_code=HTTPStatus.TOO_MANY_REQUESTS, code="TOO_MANY_ATTEMPTS", title=title)


def uninitialized(detail: str) -> AppError:
    return AppError(
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        code="IAM_UNINITIALIZED",
        title="身份服务尚未完成初始化",
        detail=detail,
    )


def password_change_required() -> AppError:
    return forbidden(code="PASSWORD_CHANGE_REQUIRED", title="请先修改初始密码")
