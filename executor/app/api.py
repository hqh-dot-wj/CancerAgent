"""POST /v1/executions（docs/design/executor-v1.md 4.2）和 GET /v1/runtimes（store-v1.md 8.3）。

- 请求体是 ExecuteRequest，平台一律发 application/protobuf；JSON 只为调试保留；
- 执行失败也返回 200，原因在 error_code 里；400、413、415、422 是请求本身不对，503 是没就绪；
- 请求体上限 1 MiB，带包、带工作区的 32 MiB（body.py）。超过 1 MiB 的要占一个名额，占到包和工作区
  写进沙箱为止；没写进去请求就结束了的（请求不对、等不到执行名额、出错、断开），结束时还；
- 平台断开连接时（运行被取消、整次运行超时），取消这次执行，容器在后台强删；
- 运行环境清单在启动自检时就从运行镜像里读好了，没就绪时同样是 503。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

from fastapi import APIRouter, Request, Response
from starlette.requests import ClientDisconnect
from starlette.types import Receive

from app.body import read_execute_request
from app.errors import ExecutorError
from app.execution import ExecutionService, Lease, SandboxBusy
from app.frame import failure_response
from app.generated.executor.v1 import executor_pb2
from app.plan import ExecutionPlan
from app.runtimes import RuntimeManifest
from app.service import ExecutorService
from app.transport import encode_proto_response
from app.validation import validate_request
from runner.protocol import SANDBOX_BUSY

logger = logging.getLogger(__name__)

REQUEST_BODY_MAX_BYTES = 1024 * 1024
BUNDLE_BODY_MAX_BYTES = 32 * 1024 * 1024  # 带 package 或 workspace 的
HTTP_SERVICE_UNAVAILABLE = 503
CLIENT_CLOSED_REQUEST = 499  # 平台已经断开，这个状态码不会有人收到，只进访问日志

router = APIRouter()
# 平台断开后被取消的执行：留个引用，等它在后台收完尾
_abandoned: set[asyncio.Task[Any]] = set()


def _service(request: Request) -> ExecutorService:
    service: ExecutorService = request.app.state.service
    return service


def _ready(service: ExecutorService) -> tuple[ExecutionService, RuntimeManifest]:
    """就绪了才有执行服务和运行环境；没就绪是 503。"""
    if not service.ready or service.executions is None or service.runtime is None:
        raise ExecutorError(
            status_code=HTTP_SERVICE_UNAVAILABLE,
            code="EXECUTOR_NOT_READY",
            title="执行服务没有就绪",
            detail="自检没通过或者还在启动，详见 /readyz",
        )
    return service.executions, service.runtime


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


async def _run(
    request: Request, executions: ExecutionService, plan: ExecutionPlan, lease: Lease
) -> executor_pb2.ExecuteResponse | None:
    """跑到有结果；平台先断开时返回 None。包和工作区一放掉就还名额，不用等代码跑完。"""
    payload = plan.payload
    if payload is not None:
        payload.on_release = lease.release
    try:
        return await run_until_disconnect(request, executions.execute(plan))
    finally:
        if payload is not None:
            payload.release()  # 断开时执行还在后台收尾，包不等它


@router.post("/v1/executions", tags=["executions"])
async def create_execution(request: Request) -> Response:
    service = _service(request)
    executions, _ = _ready(service)
    with service.bodies.lease() as lease:
        try:
            message = await read_execute_request(
                request, lease, small=REQUEST_BODY_MAX_BYTES, large=BUNDLE_BODY_MAX_BYTES
            )
        except SandboxBusy:
            logger.warning("占着内存的大请求太多，这次没有接")
            return encode_proto_response(request, failure_response(SANDBOX_BUSY))
        except ClientDisconnect:
            return Response(status_code=CLIENT_CLOSED_REQUEST)
        plan = validate_request(message, service.settings)
        del message  # 包和工作区已经拷进 plan，写进沙箱以后就放掉，这里不再留一份
        response = await _run(request, executions, plan, lease)
    if response is None:
        return Response(status_code=CLIENT_CLOSED_REQUEST)
    return encode_proto_response(request, response)


@router.get("/v1/runtimes", tags=["runtimes"])
async def list_runtimes(request: Request) -> Response:
    _, runtime = _ready(_service(request))
    return encode_proto_response(
        request, executor_pb2.ListRuntimesResponse(runtimes=[runtime.message()])
    )
