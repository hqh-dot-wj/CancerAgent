"""业务接口的总路由，前缀 /store/api/v1。

改状态的请求要带请求头 X-Store-Client（docs/design/store-v1.md 4.2）：浏览器跨站发不出自定义请求头，
配合 SameSite=Strict 的 Cookie 防跨站请求。
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Depends, Request

from app.accounts.api import router as accounts_router
from app.errors import ProblemDetail, StoreError
from app.packages.api import router as packages_router
from app.publishers.api import router as publishers_router
from app.review.api import router as review_router
from app.tuf.api import router as tuf_router

API_PREFIX = "/store/api/v1"
CLIENT_HEADER = "X-Store-Client"
NUL = "\x00"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


async def require_client_header(request: Request) -> None:
    if request.method not in _SAFE_METHODS and not request.headers.get(CLIENT_HEADER):
        raise StoreError(
            status_code=HTTPStatus.FORBIDDEN,
            code="CLIENT_HEADER_REQUIRED",
            title=f"请求缺少 {CLIENT_HEADER} 请求头",
        )


async def reject_nul(request: Request) -> None:
    """路径和查询参数里不能有 NUL：PostgreSQL 的文本存不了，查询和记审计都会出错。"""
    values = [request.url.path, *request.path_params.values(), *request.query_params.values()]
    if any(NUL in str(value) for value in values):
        raise StoreError(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
            code="VALIDATION_ERROR",
            title="路径和查询参数里不能有空字符",
        )


api_router = APIRouter(
    prefix=API_PREFIX,
    dependencies=[Depends(require_client_header), Depends(reject_nul)],
    responses={"default": {"model": ProblemDetail, "description": "problem+json 错误"}},
)
for module_router in (
    accounts_router,
    publishers_router,
    packages_router,
    review_router,
    tuf_router,
):
    api_router.include_router(module_router)
