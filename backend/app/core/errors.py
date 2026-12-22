"""RFC 9457 (application/problem+json) 统一异常与全局错误处理器。"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import request_id_var
from app.core.utils.json_util import dumps_str

logger = logging.getLogger(__name__)
PROBLEM_MEDIA_TYPE = "application/problem+json"


class ProblemDetail(BaseModel):
    """RFC 9457 Problem Details 标准响应结构。"""

    type: str = Field(default="about:blank", description="问题类型 URI")
    title: str = Field(description="简短可读的错误标题")
    status: int = Field(description="HTTP 状态码")
    detail: str | None = Field(default=None, description="具体错误说明")
    instance: str | None = Field(default=None, description="出错请求路径")
    code: str | None = Field(default=None, description="平台内部机器可读错误码")
    request_id: str | None = Field(default=None, description="便于日志检索的链路请求 ID")


class AppError(Exception):
    """平台统一业务与安全异常基类。

    extensions 是 RFC 9457 的扩展成员，原样并进响应体，如 GRAPH_INVALID 的 issues、
    toolhub 409 的 references。和标准成员重名的键渲染时丢弃，不会盖掉 code、status 等。
    """

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        title: str,
        detail: str | None = None,
        error_type: str = "about:blank",
        extensions: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(detail or title)
        self.status_code = status_code
        self.code = code
        self.title = title
        self.detail = detail
        self.error_type = error_type
        self.extensions: Mapping[str, Any] = MappingProxyType(dict(extensions or {}))


# 扩展成员不能用的名字：RFC 9457 的标准成员，加上平台自己的 code、request_id
RESERVED_PROBLEM_MEMBERS = frozenset(ProblemDetail.model_fields)


def _current_request_id(request: Request) -> str | None:
    return request_id_var.get() or request.headers.get("x-request-id") or None


def problem_response(request: Request, exc: AppError) -> JSONResponse:
    """把 AppError 渲染成 problem+json 响应。

    需要「返回错误但仍提交请求事务」的接口（如登录失败要记下失败次数）直接 return 它，而不是 raise。
    """
    body = ProblemDetail(
        type=exc.error_type,
        title=exc.title,
        status=exc.status_code,
        detail=exc.detail,
        instance=str(request.url.path),
        code=exc.code,
        request_id=_current_request_id(request),
    )
    # 按名字过滤而不是按 content 里已有的键：detail 为空时不出现在 content 里，也不能被扩展成员补上
    extensions = {
        name: value
        for name, value in exc.extensions.items()
        if name not in RESERVED_PROBLEM_MEMBERS
    }
    content = body.model_dump(exclude_none=True) | jsonable_encoder(extensions)
    return JSONResponse(
        status_code=exc.status_code,
        content=content,
        media_type=PROBLEM_MEDIA_TYPE,
    )


def register_error_handlers(app: FastAPI) -> None:
    """为 FastAPI 实例注册 RFC 9457 全局异常处理器（含 500 兜底）。"""

    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return problem_response(request, exc)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # 剥离原始 input/ctx，防止格式校验失败时把误填的明文 API Key 等敏感字段回显到响应中
        sanitized_errors = [
            {
                "loc": list(err.get("loc", ())),
                "msg": str(err.get("msg", "")),
                "type": str(err.get("type", "")),
            }
            for err in exc.errors()
        ]
        body = ProblemDetail(
            type="https://agent-platform.internal/problems/validation-error",
            title="请求参数校验失败",
            status=422,
            detail=dumps_str(sanitized_errors),
            instance=str(request.url.path),
            code="VALIDATION_ERROR",
            request_id=_current_request_id(request),
        )
        return JSONResponse(
            status_code=422,
            content=body.model_dump(exclude_none=True),
            media_type=PROBLEM_MEDIA_TYPE,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        body = ProblemDetail(
            type="about:blank",
            title=str(exc.detail) if exc.detail else "HTTP 请求异常",
            status=exc.status_code,
            instance=str(request.url.path),
            code=f"HTTP_{exc.status_code}",
            request_id=_current_request_id(request),
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=body.model_dump(exclude_none=True),
            media_type=PROBLEM_MEDIA_TYPE,
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        req_id = _current_request_id(request)
        logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
        body = ProblemDetail(
            type="https://agent-platform.internal/problems/internal-error",
            title="服务内部错误",
            status=500,
            detail="服务器处理请求时发生未预期异常，请携带 request_id 联系管理员",
            instance=str(request.url.path),
            code="INTERNAL_SERVER_ERROR",
            request_id=req_id,
        )
        return JSONResponse(
            status_code=500,
            content=body.model_dump(exclude_none=True),
            media_type=PROBLEM_MEDIA_TYPE,
        )
