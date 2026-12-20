"""store-api RFC 9457 (application/problem+json) 统一异常处理器。"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.middleware import request_id_var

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


class StoreError(Exception):
    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        title: str,
        detail: str | None = None,
    ) -> None:
        super().__init__(detail or title)
        self.status_code = status_code
        self.code = code
        self.title = title
        self.detail = detail


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StoreError)
    async def _handle_store_error(request: Request, exc: StoreError) -> JSONResponse:
        body = ProblemDetail(
            title=exc.title,
            status=exc.status_code,
            detail=exc.detail,
            instance=str(request.url.path),
            code=exc.code,
            request_id=request_id_var.get() or None,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=body.model_dump(exclude_none=True),
            media_type=PROBLEM_MEDIA_TYPE,
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        body = ProblemDetail(
            title="仓库请求参数校验失败",
            status=422,
            detail=str(exc.errors()),
            instance=str(request.url.path),
            code="VALIDATION_ERROR",
            request_id=request_id_var.get() or None,
        )
        return JSONResponse(
            status_code=422,
            content=body.model_dump(exclude_none=True),
            media_type=PROBLEM_MEDIA_TYPE,
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Store API unhandled error on %s %s", request.method, request.url.path)
        body = ProblemDetail(
            title="仓库服务内部异常",
            status=500,
            detail="服务处理请求时发生未预期异常",
            instance=str(request.url.path),
            code="STORE_INTERNAL_ERROR",
            request_id=request_id_var.get() or None,
        )
        return JSONResponse(
            status_code=500,
            content=body.model_dump(exclude_none=True),
            media_type=PROBLEM_MEDIA_TYPE,
        )
