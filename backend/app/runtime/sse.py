"""运行事件的 SSE（docs/design/agent-v1.md 第 6.2 节）。

- 每条事件 id、event、data 三行；id 是 Redis Stream 的条目 ID，带 Last-Event-ID 请求头或
  last_event_id 查询参数从它之后续传。
- 没有输出满 15 秒发一行注释 `: ping`；收到 run.end、run.error 后关闭；没有新事件满 10 分钟也关闭
  （暂停时），客户端重连即可。
- 读不到事件时到库里看运行结束了没有：结束了再等一小会儿，真正的终态事件还没来（流已过期，
  或者没发出来），就按库里的结果合成一条再关闭。
- 客户端断开后不再读 Redis：每轮读之前问一次，Starlette 取消流时也会在等待处退出。
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.redis import RunEventStream, StreamEvent
from app.runtime import repo, views
from app.runtime.engine.events import TERMINAL_EVENTS
from app.runtime.views import TerminalEvent

__all__ = [
    "IDLE_CLOSE_SECONDS",
    "PING_FRAME",
    "PING_INTERVAL_SECONDS",
    "SSE_HEADERS",
    "STREAM_START_ID",
    "EventSource",
    "format_event",
    "read_block_ms",
    "resolve_last_event_id",
    "run_event_source",
    "stream_frames",
]

PING_INTERVAL_SECONDS = 15.0
IDLE_CLOSE_SECONDS = 600.0
# 库里已经结束、流里还没有终态事件时，再等这么久：引擎先提交、后发事件，中间有一小段空档
TERMINAL_GRACE_MS = 1000
# 没有事件时，隔这么久才再查一次库
END_CHECK_INTERVAL_SECONDS = 15.0
# 一次 XREAD 最多阻塞这么久，而且不超过 Redis socket 超时的一半，否则空闲的流会读超时
READ_BLOCK_MAX_MS = 3000
MS_PER_SECOND = 1000
STREAM_START_ID = "0-0"
PING_FRAME = ": ping\n\n"
# nginx 不缓冲；浏览器和代理都不缓存
SSE_HEADERS: Mapping[str, str] = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
_STREAM_ID = re.compile(r"\d{1,20}-\d{1,20}")
_LINE_BREAKS = re.compile(r"[\r\n]")

# 从游标之后读一批事件；block_ms 为 None 时不阻塞
ReadEvents = Callable[[str, int | None], Awaitable[list[StreamEvent]]]


@dataclass(frozen=True, slots=True)
class EventSource:
    """事件流要的外部依赖，测试里换成脚本化的替身。

    read：Redis Stream 的读取；ended：运行已经结束时返回按库里结果合成的终态事件，否则 None；
    disconnected：客户端是否已断开。
    """

    read: ReadEvents
    ended: Callable[[], Awaitable[TerminalEvent | None]]
    disconnected: Callable[[], Awaitable[bool]]
    block_ms: int
    clock: Callable[[], float] = field(default=time.monotonic)


def resolve_last_event_id(header: str | None, query: str | None) -> str:
    """请求头优先；不是条目 ID 的格式（毫秒-序号）就从头读，客户端按 id 去重。"""
    for raw in (header, query):
        candidate = (raw or "").strip()
        if candidate:
            return candidate if _STREAM_ID.fullmatch(candidate) else STREAM_START_ID
    return STREAM_START_ID


def format_event(event_id: str, name: str, data: Mapping[str, Any]) -> str:
    """data 是紧凑 JSON，本身没有换行；id 和事件名去掉换行，免得拆坏帧。"""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    safe_id = _LINE_BREAKS.sub("", event_id)
    safe_name = _LINE_BREAKS.sub("", name)
    return f"id: {safe_id}\nevent: {safe_name}\ndata: {payload}\n\n"


def _terminal_frame(event: TerminalEvent) -> str:
    return format_event(event.event_id, event.name.value, event.data.model_dump(mode="json"))


class _Streamer:
    def __init__(self, source: EventSource, cursor: str) -> None:
        self._source = source
        self._cursor = cursor
        now = source.clock()
        self._last_output = now
        self._last_event = now
        self._next_end_check = now  # 第一次读不到就去库里看：流可能早已过期

    async def frames(self) -> AsyncIterator[str]:
        block: int | None = None  # 第一次不阻塞，流已过期时尽快合成终态
        while not await self._source.disconnected():
            events = await self._source.read(self._cursor, block)
            block = self._source.block_ms
            if not events:
                events, ending = await self._check_end()
                if ending is not None:
                    yield ending
                    return
            if events:
                for event in events:
                    yield format_event(event.event_id, event.event_type, event.data)
                    self._cursor = event.event_id
                    if event.event_type in TERMINAL_EVENTS:
                        return
                self._touch(event_seen=True)
                continue
            if self._source.clock() - self._last_event >= IDLE_CLOSE_SECONDS:
                return
            if self._source.clock() - self._last_output >= PING_INTERVAL_SECONDS:
                self._touch(event_seen=False)
                yield PING_FRAME

    def _touch(self, *, event_seen: bool) -> None:
        now = self._source.clock()
        self._last_output = now
        if event_seen:
            self._last_event = now

    async def _check_end(self) -> tuple[list[StreamEvent], str | None]:
        """运行结束了：等一小会儿真正的终态事件，等到了照常转发，等不到就合成一条。"""
        now = self._source.clock()
        if now < self._next_end_check:
            return [], None
        self._next_end_check = now + END_CHECK_INTERVAL_SECONDS
        ending = await self._source.ended()
        if ending is None:
            return [], None
        late = await self._source.read(self._cursor, min(TERMINAL_GRACE_MS, self._source.block_ms))
        return (late, None) if late else ([], _terminal_frame(ending))


def stream_frames(source: EventSource, *, last_event_id: str) -> AsyncIterator[str]:
    """SSE 的帧，交给 EventStreamResponse 逐块发送。"""
    return _Streamer(source, last_event_id).frames()


def read_block_ms(settings: Settings) -> int:
    half = int(settings.redis_socket_timeout_seconds * MS_PER_SECOND / 2)
    return max(1, min(READ_BLOCK_MAX_MS, half))


def run_event_source(
    events: RunEventStream,
    factory: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    *,
    disconnected: Callable[[], Awaitable[bool]],
    block_ms: int,
) -> EventSource:
    """查库用自己的短会话：请求的会话在开始发送响应之前就已经关了。"""
    key = str(run_id)

    async def read(cursor: str, block: int | None) -> list[StreamEvent]:
        return await events.read(key, last_event_id=cursor, block_ms=block)

    async def ended() -> TerminalEvent | None:
        async with factory() as session:
            row = await repo.get_run_outcome(session, run_id)
        return views.terminal_event(row) if row is not None else None

    return EventSource(read=read, ended=ended, disconnected=disconnected, block_ms=block_ms)
