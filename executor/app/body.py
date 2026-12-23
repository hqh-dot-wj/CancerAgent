"""执行请求体的读取（docs/design/executor-v1.md 4.2，store-v1.md 8.1）。

- 带 package 或 workspace 的请求体最多 32 MiB，别的仍是 1 MiB。有没有这两个字段要解析了才知道，
  所以先按 32 MiB 收，解析后超过 1 MiB 又没有这两个字段的报 413，解析不了的也一样；
- 超过 1 MiB 的先占一个名额再接着读，同时占着内存的大请求有限。读完不还：包和工作区还在内存里，
  要等写进沙箱、或者这次请求结束才还（api.py）；
- 等不到名额是 SANDBOX_BUSY（SandboxBusy），和等执行名额超时一样，平台可以稍后重试；
- 占着名额的读要在限时内读完，慢的连接不能一直占着。
"""

from __future__ import annotations

import asyncio

from fastapi import Request

from app.errors import ExecutorError
from app.execution import Lease
from app.generated.executor.v1 import executor_pb2
from app.transport import (
    HTTP_BAD_REQUEST,
    body_too_large,
    declared_length,
    decode_proto_body,
)

LARGE_BODY_READ_TIMEOUT_S = 30.0
HTTP_REQUEST_TIMEOUT = 408


class _Body:
    """边读边数的请求体，可以分几次接着读。"""

    def __init__(self, request: Request) -> None:
        self._stream = request.stream()
        self._chunks: list[bytes] = []
        self._size = 0

    async def read_past(self, limit: int) -> bool:
        """接着读，读到超过 limit 字节为止，返回超过了没有；没超过就是整个读完了。"""
        while self._size <= limit:
            chunk = await anext(self._stream, None)
            if chunk is None:
                return False
            self._chunks.append(chunk)
            self._size += len(chunk)
        return True

    def content(self) -> bytes:
        return b"".join(self._chunks)


def _decode_large(request: Request, raw: bytes, small: int) -> executor_pb2.ExecuteRequest:
    """超过 1 MiB 的只有带包、带工作区的才收。解析不了就看不出带没带，也按 413 报。"""
    try:
        message = decode_proto_body(request, raw, executor_pb2.ExecuteRequest)
    except ExecutorError as exc:
        if exc.status_code != HTTP_BAD_REQUEST:
            raise
        raise body_too_large(small) from exc
    if not message.package and not message.workspace:
        raise body_too_large(small)
    return message


async def _read_large(
    request: Request, body: _Body, *, small: int, large: int
) -> executor_pb2.ExecuteRequest:
    try:
        async with asyncio.timeout(LARGE_BODY_READ_TIMEOUT_S):
            exceeded = await body.read_past(large)
    except TimeoutError:
        raise ExecutorError(
            status_code=HTTP_REQUEST_TIMEOUT,
            code="REQUEST_BODY_TIMEOUT",
            title="请求体没有按时收完",
            detail=f"超过 {small} 字节的请求体要在 {LARGE_BODY_READ_TIMEOUT_S:.0f} 秒内传完",
        ) from None
    if exceeded:
        raise body_too_large(large)
    return _decode_large(request, body.content(), small)


async def read_execute_request(
    request: Request, lease: Lease, *, small: int, large: int
) -> executor_pb2.ExecuteRequest:
    """读出并解析一个执行请求。small、large 是不带和带包、工作区时的上限。

    太大是 413。大请求会占上 lease，什么时候还由调用方定；等不到名额抛 SandboxBusy。
    """
    declared = declared_length(request)
    if declared > large:
        raise body_too_large(large)
    body = _Body(request)
    if declared <= small and not await body.read_past(small):
        return decode_proto_body(request, body.content(), executor_pb2.ExecuteRequest)
    await lease.acquire()
    return await _read_large(request, body, small=small, large=large)
