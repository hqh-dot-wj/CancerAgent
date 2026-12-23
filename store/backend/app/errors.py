"""仓库接口的错误：RFC 9457（application/problem+json）统一异常处理。

业务错误抛 StoreError；issues 这类扩展成员放 extensions，和标准成员平级返回。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.middleware import common_headers, loggable_path, request_id_var

logger = logging.getLogger(__name__)
PROBLEM_MEDIA_TYPE = "application/problem+json"


class ProblemDetail(BaseModel):
    type: str = Field(default="about:blank")
    title: str
    status: int
    detail: str | None = None
    instance: str | None = None
    code: str | None = None
    request_id: str | None = None


class IssueOut(BaseModel):
    """包的一处问题（docs/api/agentpkg/README.md）。"""

    code: str
    path: str = Field(description="包内路径；清单里的位置是 manifest.json# 加 JSON Pointer")
    message: str


class PackageProblem(ProblemDetail):
    """上传被拒绝时另带 issues。"""

    issues: list[IssueOut] | None = None


class StoreError(Exception):
    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        title: str,
        detail: str | None = None,
        extensions: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(detail or title)
        self.status_code = status_code
        self.code = code
        self.title = title
        self.detail = detail
        self.extensions = dict(extensions or {})


def bad_request(code: str, title: str, detail: str | None = None) -> StoreError:
    return StoreError(status_code=HTTPStatus.BAD_REQUEST, code=code, title=title, detail=detail)


def unauthorized(code: str, title: str, detail: str | None = None) -> StoreError:
    return StoreError(status_code=HTTPStatus.UNAUTHORIZED, code=code, title=title, detail=detail)


def forbidden(code: str = "PERMISSION_DENIED", title: str = "没有权限") -> StoreError:
    return StoreError(status_code=HTTPStatus.FORBIDDEN, code=code, title=title)


def not_found(code: str, title: str) -> StoreError:
    return StoreError(status_code=HTTPStatus.NOT_FOUND, code=code, title=title)


def conflict(code: str, title: str, detail: str | None = None) -> StoreError:
    return StoreError(status_code=HTTPStatus.CONFLICT, code=code, title=title, detail=detail)


def too_many_requests(code: str, title: str, detail: str | None = None) -> StoreError:
    return StoreError(
        status_code=HTTPStatus.TOO_MANY_REQUESTS, code=code, title=title, detail=detail
    )


# 框架自己抛的错误，标题默认是英文
FRAMEWORK_TITLES: Mapping[int, str] = {
    HTTPStatus.NOT_FOUND: "没有这个接口",
    HTTPStatus.METHOD_NOT_ALLOWED: "接口不支持这个方法",
}


def _response(
    request: Request, body: ProblemDetail, extensions: Mapping[str, Any] | None = None
) -> JSONResponse:
    body.instance = str(request.url.path)
    body.request_id = request_id_var.get() or None
    content = {**(extensions or {}), **body.model_dump(exclude_none=True)}
    return JSONResponse(status_code=body.status, content=content, media_type=PROBLEM_MEDIA_TYPE)


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StoreError)
    async def _handle_store_error(request: Request, exc: StoreError) -> JSONResponse:
        body = ProblemDetail(
            title=exc.title, status=exc.status_code, detail=exc.detail, code=exc.code
        )
        return _response(request, body, exc.extensions)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        # 只给位置和说明：exc.errors() 里带着输入的原文，可能是密码
        issues = [
            {"path": "/" + "/".join(map(str, item["loc"])), "message": str(item["msg"])}
            for item in exc.errors()
        ]
        body = ProblemDetail(
            title="仓库请求参数校验失败",
            status=HTTPStatus.UNPROCESSABLE_ENTITY,
            detail="；".join(f"{item['path']}：{item['message']}" for item in issues),
            code="VALIDATION_ERROR",
        )
        return _response(request, body)

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """框架自己抛的：没有这个路径、方法不对。"""
        body = ProblemDetail(
            title=FRAMEWORK_TITLES.get(exc.status_code) or HTTPStatus(exc.status_code).phrase,
            status=exc.status_code,
            code=f"HTTP_{exc.status_code}",
        )
        response = _response(request, body)
        response.headers.update(exc.headers or {})
        return response

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        path = loggable_path(request.url.path)
        logger.exception("Store API unhandled error on %s %s", request.method, path)
        body = ProblemDetail(
            title="仓库服务内部异常",
            status=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail="服务处理请求时发生未预期异常",
            code="STORE_INTERNAL_ERROR",
        )
        response = _response(request, body)
        # 这个响应在 RequestContextMiddleware 外面写出，它加的头要自己补上
        response.headers.update(common_headers(request_id_var.get()))
        return response
