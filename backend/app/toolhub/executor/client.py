"""平台连 executor 的客户端（docs/design/executor-v1.md 8.1、8.2），归 P1。

- 一个应用级的 httpx.AsyncClient，第一次执行时才建，api 关停时经 ToolhubServiceImpl.aclose 关掉
  （worker 不关，进程退出时由系统回收）。直连 EXECUTOR_BASE_URL，不走出口代理，也不读代理环境变量
  （trust_env=False）：executor 在执行区；
- https 时按 EXECUTOR_CA_BUNDLE 校验服务端证书（不填用系统的 CA），带上平台的客户端证书
  EXECUTOR_CLIENT_CERT、EXECUTOR_CLIENT_KEY（mTLS）；开发环境走 http，不用证书；
- 不复用连接：一次执行一条连接，响应读完就关。连接断开是 executor 杀掉容器的信号，不复用也就不会
  遇到空闲连接被对方关掉、发出去才报错，分不清代码跑没跑的情况；
- POST /v1/executions，请求和响应都是 protobuf（core/transport/codecs.py 的 ProtobufCodec）；
- 超时：建连、写请求、等连接取 EXECUTOR_CONNECT_TIMEOUT_MS；读取取 limits.timeout_ms 加 5 秒；
  响应最多读 4 MiB；
- 被取消（运行取消、整次运行超时）时 CancelledError 照样抛出，httpx 随之关掉这条连接，executor
  看到断开就杀掉容器；
- 不自动重试。没拿到 ExecuteResponse 的都换成 ExecutorFailure 返回（errors.py），不抛异常；
  证书文件读不了这类部署错误照常抛出，由 runtime 记成 INTERNAL_ERROR。
  日志只记幂等键、run_id 和原因，不记地址、源码、参数和输出。
"""

from __future__ import annotations

import logging
import ssl
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from app.core.config import Settings
from app.core.errors import AppError
from app.core.http_safety import ResponseTooLargeError, read_response_bounded
from app.core.transport.codecs import PROTOBUF_MEDIA_TYPE, ProtobufCodec
from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_STATUS_FAILED,
    EXECUTION_STATUS_SUCCEEDED,
    ExecuteRequest,
    ExecuteResponse,
)
from app.toolhub.executor.errors import (
    ExecutorCode,
    ExecutorFailure,
    failure_of_error,
    failure_of_status,
)

__all__ = [
    "EXECUTIONS_PATH",
    "READ_GRACE_SECONDS",
    "RESPONSE_MAX_BYTES",
    "ExecutorCaller",
    "ExecutorClient",
    "ExecutorReply",
]

logger = logging.getLogger(__name__)

EXECUTIONS_PATH = "/v1/executions"
# 读超时比执行上限多等的秒数：executor 在截止时间加 3 秒强杀容器，再留 2 秒给它回响应
READ_GRACE_SECONDS = 5.0
# 输出最多 1 MiB，加上两份 64 KiB 的预览、8 KiB 的 traceback，4 MiB 绰绰有余
RESPONSE_MAX_BYTES = 4 * 1024 * 1024
MAX_CONNECTIONS = 100
_MS_PER_SECOND = 1000
_HTTPS = "https"
_HEADERS = {"content-type": PROTOBUF_MEDIA_TYPE, "accept": PROTOBUF_MEDIA_TYPE}
_CODEC = ProtobufCodec()
_KNOWN_STATUSES = frozenset({EXECUTION_STATUS_SUCCEEDED, EXECUTION_STATUS_FAILED})
_INVALID_REPLY = "工具执行服务的响应不合协议"
_REPLY_TOO_LARGE = "工具执行服务的响应超过上限"

type ExecutorReply = ExecuteResponse | ExecutorFailure


class ExecutorCaller(Protocol):
    """run_code 依赖的窄接口；测试经 ExecutionOverrides.executor 换成假的。"""

    async def execute(self, request: ExecuteRequest) -> ExecutorReply:
        """发一次执行；没拿到 ExecuteResponse 时返回 ExecutorFailure，被取消时照样抛出。"""
        ...

    async def aclose(self) -> None: ...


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


def _decoded(raw: bytes) -> ExecuteResponse | None:
    """解开响应；解不开、status 不是成功或失败的为 None。"""
    try:
        reply = _CODEC.decode(raw, ExecuteResponse)
    except AppError:
        return None
    if not isinstance(reply, ExecuteResponse) or reply.status not in _KNOWN_STATUSES:
        return None
    return reply


class ExecutorClient:
    """ExecutorCaller 的实现。"""

    def __init__(
        self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._url = settings.executor_base_url.strip().rstrip("/") + EXECUTIONS_PATH
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = build_executor_http(self._settings, self._transport)
        return self._client

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    def _timeout(self, request: ExecuteRequest) -> httpx.Timeout:
        setup = self._settings.executor_connect_timeout_ms / _MS_PER_SECOND
        read = request.limits.timeout_ms / _MS_PER_SECOND + READ_GRACE_SECONDS
        return httpx.Timeout(setup, read=read)

    async def _post(self, body: bytes, timing: httpx.Timeout) -> httpx.Response:
        client = self._http()
        outgoing = client.build_request(
            "POST", self._url, content=body, headers=_HEADERS, timeout=timing
        )
        response = await client.send(outgoing, stream=True)
        try:
            return await read_response_bounded(response, max_response_bytes=RESPONSE_MAX_BYTES)
        finally:
            await response.aclose()

    async def execute(self, request: ExecuteRequest) -> ExecutorReply:
        try:
            response = await self._post(_CODEC.encode(request), self._timeout(request))
        except httpx.HTTPError as exc:
            return self._failed(request, failure_of_error(exc), type(exc).__name__)
        except ResponseTooLargeError:
            failure = ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, _REPLY_TOO_LARGE)
            return self._failed(request, failure, "reply_too_large")
        if response.status_code != httpx.codes.OK:
            failure = failure_of_status(response.status_code)
            return self._failed(request, failure, f"http_{response.status_code}")
        reply = _decoded(response.content)
        if reply is None:
            failure = ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, _INVALID_REPLY)
            return self._failed(request, failure, "invalid_reply")
        return reply

    def _failed(
        self, request: ExecuteRequest, failure: ExecutorFailure, cause: str
    ) -> ExecutorFailure:
        # request_id 是平台的幂等键，不是 HTTP 请求的 request_id（日志上下文里那个）
        logger.warning(
            "toolhub.executor.failed",
            extra={
                "idempotency_key": request.request_id,
                "run_id": request.run_id,
                "error_code": failure.code.value,
                "cause": cause,
            },
        )
        return failure
