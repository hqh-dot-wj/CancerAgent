"""每个进程一个连接池（docs/design/toolhub-v1.md 4.2、4.3，归 B1）。

- 键是 (tool_id, 凭据指纹, tool.version)：改了工具的配置 version 就变，旧连接自然不再被用到；
  最多 200 个连接，空闲 5 分钟关闭，超出按最近最少使用淘汰（只淘汰空闲的，忙的不打断）；
- 每个连接一个后台任务：SDK 的 Client 里有任务组，进入和退出必须在同一个任务里；调用方在各自的
  任务里用它发请求。连接属于创建它的事件循环，换了循环（测试、fork 出的子进程）就丢掉旧的；
- 超时：read_timeout_seconds 已由执行侧取过最小值（4.3），外面再套多 1 秒的 asyncio.timeout；
  HTTP 的读超时按每次调用设成同一个值（transport.CallProbe）；
- 重试只有两种：旧版服务的会话失效（SessionNotFoundError：请求还没被执行，重建连接再试一次）；
  请求发出之前连接就失败了而且操作没有副作用（再试一次）。HeaderMismatch 由 SDK 重新取列表后重发；
- 幂等键放进 _meta["agent-platform/idempotency-key"]；
- 不写库、不抛业务异常：结果、失败类别和要不要排同步都在 McpCallOutcome 里；取消原样抛出。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import OrderedDict
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any, cast

from mcp import Client
from mcp.shared.exceptions import ConnectionClosedError, SessionNotFoundError
from mcp_types import CONNECTION_CLOSED, CallToolResult, RequestParamsMeta

from app.core.config import Settings
from app.toolhub.mcp.connection import ConnectSpec, connect_mode, open_client
from app.toolhub.mcp.contracts import McpCaller, McpCallOutcome, McpEndpoint, McpToolCall
from app.toolhub.mcp.errors import classify_error
from app.toolhub.mcp.results import ResultLimits, convert_result, failure_outcome
from app.toolhub.mcp.transport import CallProbe, probing

__all__ = [
    "IDEMPOTENCY_META_KEY",
    "IDLE_SECONDS",
    "MAX_CONNECTIONS",
    "McpClientPool",
    "close_shared_client_pool",
    "shared_client_pool",
]

logger = logging.getLogger(__name__)

MAX_CONNECTIONS = 200
IDLE_SECONDS = 300.0
OUTER_TIMEOUT_MARGIN_SECONDS = 1.0
CLOSE_TIMEOUT_SECONDS = 5.0
IDEMPOTENCY_META_KEY = "agent-platform/idempotency-key"
_MS_PER_SECOND = 1000

type PoolKey = tuple[str, str, int]
type Opener = Callable[[ConnectSpec, Settings], AbstractAsyncContextManager[Client]]


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * _MS_PER_SECOND)


def _idempotency_meta(key: str) -> RequestParamsMeta:
    """RequestParamsMeta 是开放的 TypedDict（PEP 728 的 extra_items=Any），可以带自定义键；
    mypy 还不支持 extra_items，会把自定义键当成多余的键，所以这里用 cast 标注。"""
    return cast(RequestParamsMeta, {IDEMPOTENCY_META_KEY: key})


class _Connection:
    """一个 MCP 连接。建连失败时 error 有值；关闭或断开后 client 为空。"""

    def __init__(self, spec: ConnectSpec, settings: Settings, opener: Opener) -> None:
        self.active = 0
        self.last_used = time.monotonic()
        self.client: Client | None = None
        self.error: Exception | None = None
        # 建连时（探测版本、握手）看到的状态码：建连失败时并进调用方的 probe 再归类
        self.connect_probe = CallProbe()
        self._ready = asyncio.Event()
        self._closing = asyncio.Event()
        self.task = asyncio.create_task(self._run(spec, settings, opener), name="toolhub-mcp")

    async def _run(self, spec: ConnectSpec, settings: Settings, opener: Opener) -> None:
        try:
            with probing(self.connect_probe):
                async with opener(spec, settings) as mcp_client:
                    self.client = mcp_client
                    self._ready.set()
                    await self._closing.wait()
        except Exception as exc:
            self.error = exc
        finally:
            self.client = None
            self._ready.set()

    @property
    def usable(self) -> bool:
        return not self._closing.is_set() and not self.task.done()

    async def wait_ready(self) -> Client:
        await self._ready.wait()
        if self.client is not None:
            return self.client
        if self.error is not None:
            raise self.error
        raise ConnectionClosedError(CONNECTION_CLOSED, "连接已关闭")

    def close(self) -> None:
        self._closing.set()


class McpClientPool:
    """McpCaller 的实现。测试可以传 opener 换掉真实的连接。"""

    def __init__(
        self,
        settings: Settings,
        *,
        max_connections: int = MAX_CONNECTIONS,
        idle_seconds: float = IDLE_SECONDS,
        opener: Opener = open_client,
    ) -> None:
        self._settings = settings
        self._limits = ResultLimits.from_settings(settings)
        self._max = max_connections
        self._idle = idle_seconds
        self._opener = opener
        self._entries: OrderedDict[PoolKey, _Connection] = OrderedDict()
        self._retired: set[_Connection] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._reaper: asyncio.Task[None] | None = None

    @property
    def size(self) -> int:
        return len(self._entries)

    async def call_tool(self, endpoint: McpEndpoint, call: McpToolCall) -> McpCallOutcome:
        started = time.monotonic()
        budget = call.read_timeout_seconds + OUTER_TIMEOUT_MARGIN_SECONDS
        probe = CallProbe(read_timeout=budget)
        try:
            async with asyncio.timeout(budget):
                result = await self._call(endpoint, call, probe)
        except Exception as exc:
            failure = classify_error(exc, probe)
            if failure.failure == "protocol" and not failure.resync:
                logger.warning("调用 MCP 工具失败：%s（%s）", endpoint.tool_id, type(exc).__name__)
            elapsed_ms = _elapsed_ms(started)
            return failure_outcome(failure, secrets=endpoint.secrets, elapsed_ms=elapsed_ms)
        return convert_result(
            result,
            output_schema=call.output_schema,
            secrets=endpoint.secrets,
            limits=self._limits,
            elapsed_ms=_elapsed_ms(started),
        )

    async def _call(self, endpoint: McpEndpoint, call: McpToolCall, probe: CallProbe) -> Any:
        try:
            return await self._call_once(endpoint, call, probe)
        except SessionNotFoundError:
            # 旧版服务的会话失效：这次请求还没被执行，连接已丢掉，重建后再试一次
            return await self._call_once(endpoint, call, probe)
        except Exception as exc:
            if call.side_effect or not classify_error(exc, probe).pre_send:
                raise
            return await self._call_once(endpoint, call, probe)

    async def _call_once(
        self, endpoint: McpEndpoint, call: McpToolCall, probe: CallProbe
    ) -> CallToolResult:
        connection = self._acquire(endpoint)
        connection.active += 1
        try:
            mcp_client = await self._ready(connection, probe)
            with probing(probe):
                return await mcp_client.call_tool(
                    call.name,
                    dict(call.arguments),
                    read_timeout_seconds=call.read_timeout_seconds,
                    meta=_idempotency_meta(call.idempotency_key),
                )
        except (SessionNotFoundError, ConnectionClosedError):
            self._discard(connection)
            raise
        finally:
            connection.active -= 1
            connection.last_used = time.monotonic()

    async def _ready(self, connection: _Connection, probe: CallProbe) -> Client:
        try:
            return await connection.wait_ready()
        except Exception:
            probe.statuses.extend(connection.connect_probe.statuses)
            probe.too_large = probe.too_large or connection.connect_probe.too_large
            self._discard(connection)
            raise

    # ------------------------------------------------------------ 连接的进出

    def _key(self, endpoint: McpEndpoint) -> PoolKey:
        return (endpoint.tool_id, endpoint.credential_fingerprint, endpoint.tool_version)

    def _acquire(self, endpoint: McpEndpoint) -> _Connection:
        self._bind_loop()
        self._sweep()
        key = self._key(endpoint)
        connection = self._entries.get(key)
        if connection is not None and connection.usable:
            self._entries.move_to_end(key)
            return connection
        mode, prior = connect_mode(endpoint.protocol_version, endpoint.server_discovery)
        spec = ConnectSpec(
            url=endpoint.server_url,
            headers=endpoint.auth_headers,
            target=endpoint.target,
            mode=mode,
            prior_discover=prior,
        )
        connection = _Connection(spec, self._settings, self._opener)
        self._entries[key] = connection
        self._ensure_reaper()
        return connection

    def _discard(self, connection: _Connection) -> None:
        for key, entry in list(self._entries.items()):
            if entry is connection:
                del self._entries[key]
        self._retire(connection)

    def _retire(self, connection: _Connection) -> None:
        """关闭连接；任务结束前留着引用，免得还没退出就被回收。"""
        connection.close()
        if not connection.task.done():
            self._retired.add(connection)
            connection.task.add_done_callback(lambda _: self._retired.discard(connection))

    def _sweep(self) -> None:
        """关掉空闲超过 5 分钟的、已经断开的；超过上限时按最近最少使用淘汰空闲的。"""
        now = time.monotonic()
        stale = [
            key
            for key, entry in self._entries.items()
            if not entry.usable or (entry.active == 0 and now - entry.last_used > self._idle)
        ]
        idle = [key for key, entry in self._entries.items() if entry.active == 0]
        excess = len(self._entries) - len(stale) - self._max + 1
        doomed = dict.fromkeys(stale + [key for key in idle if key not in stale][: max(excess, 0)])
        for key in doomed:
            self._retire(self._entries.pop(key))

    def _bind_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._entries.clear()
            self._retired.clear()
            self._reaper = None
            self._loop = loop

    def _ensure_reaper(self) -> None:
        if self._reaper is None or self._reaper.done():
            self._reaper = asyncio.create_task(self._reap(), name="toolhub-mcp-reaper")

    async def _reap(self) -> None:
        """没有新调用时也要关掉空闲的连接；池空了就退出，下次建连时再起。"""
        while self._entries:
            await asyncio.sleep(self._idle / 2)
            self._sweep()

    async def aclose(self) -> None:
        """关掉全部连接（进程退出时）；每个连接最多等 5 秒。"""
        for connection in list(self._entries.values()):
            self._retire(connection)
        self._entries.clear()
        if self._reaper is not None:
            self._reaper.cancel()
        tasks = [connection.task for connection in self._retired]
        if tasks:
            await asyncio.wait(tasks, timeout=CLOSE_TIMEOUT_SECONDS)


_SHARED: dict[int, McpClientPool] = {}


def shared_client_pool(settings: Settings) -> McpCaller:
    """本进程共用的连接池，第一次取时创建；fork 出的子进程按进程号另建一个。"""
    pid = os.getpid()
    pool = _SHARED.get(pid)
    if pool is None:
        _SHARED.clear()
        pool = McpClientPool(settings)
        _SHARED[pid] = pool
    return pool


async def close_shared_client_pool() -> None:
    """关掉本进程的共用连接池（api 关停时）；没建过时什么也不做，之后再取会新建一个。"""
    pool = _SHARED.pop(os.getpid(), None)
    if pool is not None:
        await pool.aclose()
