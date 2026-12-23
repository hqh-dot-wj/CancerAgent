"""POST /v1/executions（docs/design/executor-v1.md 4.2）。

- 请求体是 ExecuteRequest，平台一律发 application/protobuf；JSON 只为调试保留；
- 执行失败也返回 200，原因在 error_code 里；400、413、415、422 是请求本身不对，503 是没就绪；
- 请求体上限 1 MiB；
- 平台断开连接时（运行被取消、整次运行超时），取消这次执行，容器在后台强删。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

from fastapi import APIRouter, Request, Response
from starlette.types import Receive

from app.errors import ExecutorError
from app.generated.executor.v1 import executor_pb2
from app.service import ExecutorService
from app.transport import decode_proto_body, encode_proto_response, read_body_limited
from app.validation import validate_request

logger = logging.getLogger(__name__)

REQUEST_BODY_MAX_BYTES = 1024 * 1024
HTTP_SERVICE_UNAVAILABLE = 503
CLIENT_CLOSED_REQUEST = 499  # 平台已经断开，这个状态码不会有人收到，只进访问日志

router = APIRouter()
# 平台断开后被取消的执行：留个引用，等它在后台收完尾
_abandoned: set[asyncio.Task[Any]] = set()


def _service(request: Request) -> ExecutorService:
    service: ExecutorService = request.app.state.service
    return service


async def _wait_for_disconnect(receive: Receive) -> None:
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return


def _retrieve(task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        task.exception()


async def run_until_disconnect[T](request: Request, work: Coroutine[Any, Any, T]) -> T | None:
    """跑完 work 并返回结果；平台先断开时取消它，返回 None。"""
    task = asyncio.create_task(work)
    watcher = asyncio.create_task(_wait_for_disconnect(request.receive))
    watcher.add_done_callback(_retrieve)
    done: set[asyncio.Task[Any]] = set()
    try:
        done, _ = await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        watcher.cancel()
        if not task.done():
            task.cancel()
            _abandoned.add(task)
            task.add_done_callback(_abandoned.discard)
            task.add_done_callback(_retrieve)
    if task not in done:
        logger.warning("平台断开了连接，已取消这次执行")
        return None
    return task.result()


@router.post("/v1/executions", tags=["executions"])
async def create_execution(request: Request) -> Response:
    service = _service(request)
    executions = service.executions
    if not service.ready or executions is None:
        raise ExecutorError(
            status_code=HTTP_SERVICE_UNAVAILABLE,
            code="EXECUTOR_NOT_READY",
            title="执行服务没有就绪",
            detail="自检没通过或者还在启动，详见 /readyz",
        )
    raw = await read_body_limited(request, REQUEST_BODY_MAX_BYTES)
    message = decode_proto_body(request, raw, executor_pb2.ExecuteRequest)
    plan = validate_request(message, service.settings)
    response = await run_until_disconnect(request, executions.execute(plan))
    if response is None:
        return Response(status_code=CLIENT_CLOSED_REQUEST)
    return encode_proto_response(request, response)
