"""收上传的请求体（docs/design/store-v1.md 3.5、4.5）：一次一个文件，边收边数，超过上限立即停。

FastAPI 先把整个请求体收进临时文件，再跑依赖和接口函数，所以大小要在路由这一层管：先认出是谁、能不能
上传，再开始收，收的时候数着字节。FastAPI 自带的 max_body_size 用不上：它超限时回的是纯文本，没有
错误码。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Coroutine
from http import HTTPStatus
from typing import Any

from fastapi import Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from app.accounts.deps import CurrentAccount, current_account
from app.audit import AuditEvent, record_detached
from app.deps import session_factory
from app.enums import AuditOutcome
from app.errors import StoreError
from app.publishers.access import require_active_publisher

UPLOAD_ACTION = "version.upload"
_MIB = 1024 * 1024
PACKAGE_MAX_BYTES = 8 * _MIB
# 请求体里除了文件还有分隔行和文件名
_BODY_MAX_BYTES = PACKAGE_MAX_BYTES + 64 * 1024
_FORM_INVALID = "VALIDATION_ERROR"


def package_too_large() -> StoreError:
    return StoreError(
        status_code=HTTPStatus.CONTENT_TOO_LARGE,
        code="PACKAGE_TOO_LARGE",
        title=f"包文件不能超过 {PACKAGE_MAX_BYTES // _MIB} MiB",
    )


def _unreadable(exc: HTTPException) -> StoreError:
    """收请求体时抛的 HTTPException：超过上限，或者表单解析不了。"""
    if exc.status_code == HTTPStatus.CONTENT_TOO_LARGE:
        return package_too_large()
    return StoreError(
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
        code=_FORM_INVALID,
        title="上传的表单不对：只能有一个文件，字段名是 file",
    )


class _LimitedRequest(Request):
    async def stream(self) -> AsyncGenerator[bytes]:
        received = 0
        async for chunk in super().stream():
            received += len(chunk)
            if received > _BODY_MAX_BYTES:
                raise HTTPException(HTTPStatus.CONTENT_TOO_LARGE)
            yield chunk


async def _uploader(request: Request) -> CurrentAccount:
    """单独开一个会话，收文件的时候不占着数据库连接。收完以后，业务里还会再查一遍。"""
    async with session_factory(request)() as session, session.begin():
        account = await current_account(request, session)
    try:
        require_active_publisher(account)
    except StoreError as error:
        await _record_refusal(request, account, error.code)
        raise
    return account


async def _record_refusal(request: Request, account: CurrentAccount, code: str) -> None:
    """还没进业务就被拒绝的上传，也要有审计。"""
    event = AuditEvent(UPLOAD_ACTION, account.actor(), ("version", None))
    await record_detached(
        session_factory(request), event, outcome=AuditOutcome.DENIED, error_code=code
    )


class UploadRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def limited(request: Request) -> Response:
            account = await _uploader(request)
            try:
                return await handle(_LimitedRequest(request.scope, request.receive))
            except HTTPException as exc:
                # 业务里抛的都是 StoreError，这里只会是收请求体时出的错
                if isinstance(exc.__cause__, ClientDisconnect):
                    raise  # 传到一半断开了，不是被拒绝
                error = _unreadable(exc)
                await _record_refusal(request, account, error.code)
                raise error from exc
            except RequestValidationError:
                await _record_refusal(request, account, _FORM_INVALID)
                raise

        return limited


async def read_upload(file: UploadFile) -> bytes:
    data = await file.read(PACKAGE_MAX_BYTES + 1)
    if len(data) > PACKAGE_MAX_BYTES:
        raise package_too_large()
    return data
