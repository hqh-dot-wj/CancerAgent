"""平台连 executor 的客户端（docs/design/executor-v1.md 8.1、8.2，store-v1.md 8.1、8.3），归 P1。

- 一个应用级的 httpx.AsyncClient，第一次用时才建，api 关停时经 ToolhubServiceImpl.aclose 关掉
  （worker 不关，进程退出时由系统回收）。直连 EXECUTOR_BASE_URL，不走出口代理，也不读代理环境变量
  （trust_env=False）：executor 在执行区；
- https 时按 EXECUTOR_CA_BUNDLE 校验服务端证书（不填用系统的 CA），带上平台的客户端证书
  EXECUTOR_CLIENT_CERT、EXECUTOR_CLIENT_KEY（mTLS）；开发环境走 http，不用证书；
- 不复用连接：一次执行一条连接，响应读完就关。连接断开是 executor 杀掉容器的信号，不复用也就不会
  遇到空闲连接被对方关掉、发出去才报错，分不清代码跑没跑的情况；
- POST /v1/executions，请求和响应都是 protobuf（core/transport/codecs.py 的 ProtobufCodec）；
  GET /v1/runtimes 取运行环境清单，不缓存（缓存在 packages/runtimes.py）；
- 请求体上限：不带包、工作区时 1 MiB，带的合计 32 MiB。由组请求的一方发之前用
  over_request_limit 查，这里不查。响应最多读 4 MiB，技能脚本另加 16 MiB 的工作区快照；
- 超时：建连、写请求、等连接取 EXECUTOR_CONNECT_TIMEOUT_MS；读取取 limits.timeout_ms 加 5 秒，
  带包的另加 15 秒（解包、打工作区快照），取运行环境清单 5 秒。请求体分块写，写超时按块算：
  几 MiB 的制品在慢一点的网络上也写得完；
- 被取消（运行取消、整次运行超时）时 CancelledError 照样抛出，httpx 随之关掉这条连接，executor
  看到断开就杀掉容器；
- 不自动重试。没拿到合协议的响应都换成 ExecutorFailure 返回（errors.py），不抛异常；
  证书文件读不了这类部署错误照常抛出，由 runtime 记成 INTERNAL_ERROR。
  日志只记幂等键、run_id 和原因，不记地址、源码、参数和输出。
"""

from __future__ import annotations

import logging
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from google.protobuf.message import Message as ProtobufMessage

from app.core.config import Settings
from app.core.errors import AppError
from app.core.http_safety import ResponseTooLargeError, read_response_bounded
from app.core.transport.codecs import PROTOBUF_MEDIA_TYPE, ProtobufCodec
from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_KIND_SCRIPT,
    EXECUTION_STATUS_FAILED,
    EXECUTION_STATUS_SUCCEEDED,
    ExecuteRequest,
    ExecuteResponse,
    ListRuntimesResponse,
)
from app.toolhub.executor.errors import (
    ExecutorCode,
    ExecutorFailure,
    failure_of_error,
    failure_of_status,
)

__all__ = [
    "EXECUTIONS_PATH",
    "PACKAGE_GRACE_SECONDS",
    "PACKAGE_REQUEST_MAX_BYTES",
    "READ_GRACE_SECONDS",
    "REQUEST_MAX_BYTES",
    "RESPONSE_MAX_BYTES",
    "RUNTIMES_PATH",
    "SCRIPT_RESPONSE_MAX_BYTES",
    "ExecutorCaller",
    "ExecutorClient",
    "ExecutorReply",
    "RuntimesReply",
    "over_request_limit",
]

logger = logging.getLogger(__name__)

EXECUTIONS_PATH = "/v1/executions"
RUNTIMES_PATH = "/v1/runtimes"
# 读超时比执行上限多等的秒数：executor 在截止时间加 3 秒强杀容器，再留 2 秒给它回响应
READ_GRACE_SECONDS = 5.0
# 带包的再多等的秒数，同 executor 的 PAYLOAD_ALLOWANCE_S：运行器解包、解工作区，执行后打快照，都在
# 用户代码的超时之外。少等了会把已经跑完的调用报成超时
PACKAGE_GRACE_SECONDS = 15.0
RUNTIMES_READ_SECONDS = 5.0
_MIB = 1024 * 1024
# executor 的请求体上限（store-v1.md 8.1）
REQUEST_MAX_BYTES = _MIB
PACKAGE_REQUEST_MAX_BYTES = 32 * _MIB
# 输出最多 1 MiB，加上两份 64 KiB 的预览、8 KiB 的 traceback，4 MiB 绰绰有余
RESPONSE_MAX_BYTES = 4 * _MIB
# 技能脚本另带回一份工作区快照，压缩后最多 16 MiB（store-v1.md 8.4）
SCRIPT_RESPONSE_MAX_BYTES = RESPONSE_MAX_BYTES + 16 * _MIB
RUNTIMES_RESPONSE_MAX_BYTES = _MIB
WRITE_CHUNK_BYTES = 256 * 1024
MAX_CONNECTIONS = 100
_MS_PER_SECOND = 1000
_HTTPS = "https"
_ACCEPT = {"accept": PROTOBUF_MEDIA_TYPE}
_HEADERS = _ACCEPT | {"content-type": PROTOBUF_MEDIA_TYPE}
_CODEC = ProtobufCodec()
_KNOWN_STATUSES = frozenset({EXECUTION_STATUS_SUCCEEDED, EXECUTION_STATUS_FAILED})

type ExecutorReply = ExecuteResponse | ExecutorFailure
type RuntimesReply = ListRuntimesResponse | ExecutorFailure


class ExecutorCaller(Protocol):
    """连 executor 的窄接口；测试经 ExecutionOverrides.executor 换成假的。"""

    async def execute(self, request: ExecuteRequest) -> ExecutorReply:
        """发一次执行；没拿到 ExecuteResponse 时返回 ExecutorFailure，被取消时照样抛出。"""
        ...

    async def list_runtimes(self) -> RuntimesReply:
        """现有的运行环境（store-v1.md 8.3）；取不到时返回 ExecutorFailure。"""
        ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True)
class _Refused:
    """没拿到合协议的响应：给调用方的结果，和只进日志的原因。"""

    failure: ExecutorFailure
    cause: str


_REPLY_TOO_LARGE = _Refused(
    ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, "工具执行服务的响应超过上限"), "reply_too_large"
)
_INVALID_REPLY = _Refused(
    ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, "工具执行服务的响应不合协议"), "invalid_reply"
)


def over_request_limit(request: ExecuteRequest) -> bool:
    """超过 executor 的请求体上限，发了也是 413 或 422。

    包和工作区以外的部分，带不带包都不能超过 1 MiB：到了运行器那边它们是一行 JSON，上限没变
    （store-v1.md 8.2）。
    """
    size = request.ByteSize()
    blocks = len(request.package) + len(request.workspace)
    return size - blocks > REQUEST_MAX_BYTES or size > PACKAGE_REQUEST_MAX_BYTES


def _read_seconds(request: ExecuteRequest) -> float:
    grace = READ_GRACE_SECONDS + (PACKAGE_GRACE_SECONDS if request.package else 0.0)
    return request.limits.timeout_ms / _MS_PER_SECOND + grace


def _response_limit(request: ExecuteRequest) -> int:
    script = request.kind == EXECUTION_KIND_SCRIPT
    return SCRIPT_RESPONSE_MAX_BYTES if script else RESPONSE_MAX_BYTES


async def _chunks(body: bytes) -> AsyncIterator[bytes]:
    for start in range(0, len(body), WRITE_CHUNK_BYTES):
        yield body[start : start + WRITE_CHUNK_BYTES]


def _tls_context(settings: Settings) -> ssl.SSLContext:
    """校验服务端证书；配了客户端证书就带上（staging、prod 必配，见 core/config.py）。"""
    context = ssl.create_default_context(cafile=settings.executor_ca_bundle)
    if settings.executor_client_cert is not None:
        context.load_cert_chain(settings.executor_client_cert, settings.executor_client_key)
    return context


def build_executor_http(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    """连 executor 的 httpx 客户端：直连、不复用连接、不跟随重定向。transport 留给测试。"""
    https = urlsplit(settings.executor_base_url.strip()).scheme == _HTTPS
    return httpx.AsyncClient(
        verify=_tls_context(settings) if https else True,
        limits=httpx.Limits(max_connections=MAX_CONNECTIONS, max_keepalive_connections=0),
        follow_redirects=False,
        transport=transport,
        trust_env=False,
    )


def _decoded[T: ProtobufMessage](raw: bytes, expected: type[T]) -> T | None:
    """解开响应；解不开时为 None。"""
    try:
        reply = _CODEC.decode(raw, expected)
    except AppError:
        return None
    return reply if isinstance(reply, expected) else None


def _failed(refused: _Refused, **fields: str) -> ExecutorFailure:
    extra = {**fields, "error_code": refused.failure.code.value, "cause": refused.cause}
    logger.warning("toolhub.executor.failed", extra=extra)
    return refused.failure


class ExecutorClient:
    """ExecutorCaller 的实现。"""

    def __init__(
        self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._base_url = settings.executor_base_url.strip().rstrip("/")
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = build_executor_http(self._settings, self._transport)
        return self._client

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    def _timeout(self, read_seconds: float) -> httpx.Timeout:
        setup = self._settings.executor_connect_timeout_ms / _MS_PER_SECOND
        return httpx.Timeout(setup, read=read_seconds)

    async def _send(self, outgoing: httpx.Request, max_bytes: int) -> httpx.Response:
        response = await self._http().send(outgoing, stream=True)
        try:
            return await read_response_bounded(response, max_response_bytes=max_bytes)
        finally:
            await response.aclose()

    async def _exchange[T: ProtobufMessage](
        self, outgoing: httpx.Request, expected: type[T], max_bytes: int
    ) -> T | _Refused:
        try:
            response = await self._send(outgoing, max_bytes)
        except httpx.HTTPError as exc:
            return _Refused(failure_of_error(exc), type(exc).__name__)
        except ResponseTooLargeError:
            return _REPLY_TOO_LARGE
        if response.status_code != httpx.codes.OK:
            failure = failure_of_status(response.status_code)
            return _Refused(failure, f"http_{response.status_code}")
        reply = _decoded(response.content, expected)
        return reply if reply is not None else _INVALID_REPLY

    async def execute(self, request: ExecuteRequest) -> ExecutorReply:
        body = _CODEC.encode(request)
        outgoing = self._http().build_request(
            "POST",
            f"{self._base_url}{EXECUTIONS_PATH}",
            content=_chunks(body),
            # 长度写明了，httpx 就不用 chunked 编码：executor 不用读完就能判断有没有超过上限
            headers=_HEADERS | {"content-length": str(len(body))},
            timeout=self._timeout(_read_seconds(request)),
        )
        reply = await self._exchange(outgoing, ExecuteResponse, _response_limit(request))
        if isinstance(reply, ExecuteResponse) and reply.status not in _KNOWN_STATUSES:
            reply = _INVALID_REPLY
        if isinstance(reply, _Refused):
            # request_id 是平台的幂等键，不是 HTTP 请求的 request_id（日志上下文里那个）
            return _failed(reply, idempotency_key=request.request_id, run_id=request.run_id)
        return reply

    async def list_runtimes(self) -> RuntimesReply:
        outgoing = self._http().build_request(
            "GET",
            f"{self._base_url}{RUNTIMES_PATH}",
            headers=_ACCEPT,
            timeout=self._timeout(RUNTIMES_READ_SECONDS),
        )
        reply = await self._exchange(outgoing, ListRuntimesResponse, RUNTIMES_RESPONSE_MAX_BYTES)
        return _failed(reply, path=RUNTIMES_PATH) if isinstance(reply, _Refused) else reply
