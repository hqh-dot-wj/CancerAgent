"""管理面的错误（docs/design/model-hub-v2.md 第 6.9 节），统一走 problem+json。"""

from __future__ import annotations

from http import HTTPStatus

from app.core.errors import AppError

__all__ = [
    "bad_request",
    "conflict",
    "credential_not_found",
    "endpoint_not_found",
    "field_locked",
    "model_not_found",
    "not_found",
    "provider_not_found",
    "resource_in_use",
    "route_not_found",
    "space_not_found",
    "uninitialized",
]


def bad_request(code: str, title: str, detail: str) -> AppError:
    return AppError(status_code=HTTPStatus.BAD_REQUEST, code=code, title=title, detail=detail)


def conflict(code: str, title: str, detail: str) -> AppError:
    return AppError(status_code=HTTPStatus.CONFLICT, code=code, title=title, detail=detail)


def not_found(code: str, title: str, detail: str) -> AppError:
    return AppError(status_code=HTTPStatus.NOT_FOUND, code=code, title=title, detail=detail)


def uninitialized() -> AppError:
    return AppError(
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        code="MODEL_HUB_UNINITIALIZED",
        title="模型中心服务尚未完成初始化",
        detail="管理面需要数据库会话",
    )


def provider_not_found(provider_id: str) -> AppError:
    return not_found("PROVIDER_NOT_FOUND", "模型供应商不存在", f"找不到供应商 {provider_id}")


def credential_not_found(credential_id: str) -> AppError:
    return not_found("CREDENTIAL_NOT_FOUND", "凭据不存在", f"这个供应商下没有凭据 {credential_id}")


def endpoint_not_found(endpoint_id: str) -> AppError:
    return not_found("ENDPOINT_NOT_FOUND", "推理节点不存在", f"这个供应商下没有节点 {endpoint_id}")


def model_not_found(model_id: str) -> AppError:
    return not_found("MODEL_NOT_FOUND", "模型不存在", f"找不到模型 {model_id}")


def route_not_found(route_id: str) -> AppError:
    return not_found("ROUTE_NOT_FOUND", "模型路由不存在", f"找不到路由 {route_id}")


def space_not_found(space_id: int) -> AppError:
    return not_found("EMBEDDING_SPACE_NOT_FOUND", "向量空间不存在", f"找不到向量空间 {space_id}")


def resource_in_use(count: int) -> AppError:
    """删除时有引用；前端另拉引用列表展示。"""
    return conflict("MODEL_HUB_RESOURCE_IN_USE", "仍在被引用，不能删除", f"被 {count} 处引用")


def field_locked(field: str, detail: str) -> AppError:
    return conflict("MODEL_HUB_FIELD_LOCKED", f"{field} 不能修改", detail)
