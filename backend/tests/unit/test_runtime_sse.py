"""运行事件的 SSE（docs/design/agent-v1.md 第 6.2 节），用脚本化的事件源跑，不连 Redis、数据库。

- 帧的格式：id、event、data 三行加空行，data 是紧凑 JSON；
- 续传：Last-Event-ID 请求头优先，其次 last_event_id 查询参数，格式不对从头读；
- 收到 run.end、run.error 后关闭，后面的事件不再转发；
- 没有输出满 15 秒发 `: ping`；没有新事件满 10 分钟关闭；
- 流已过期（读不到、库里已结束）时按库里的结果合成终态事件；真正的终态事件晚到一点时照常转发；
- 客户端断开以后不再读。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from app.core.config import Settings
from app.core.redis import StreamEvent
from app.runtime.engine.events import RunEndData, RunEventName, RunUsage
from app.runtime.sse import (
    IDLE_CLOSE_SECONDS,
    PING_FRAME,
    STREAM_START_ID,
    TERMINAL_GRACE_MS,
    EventSource,
    format_event,
    read_block_ms,
    resolve_last_event_id,
    stream_frames,
)
from app.runtime.views import TerminalEvent

pytestmark = pytest.mark.unit

BLOCK_MS = 2500
# 每次读的阻塞时间：脚本化的时钟每读一次往前走这么多秒
READ_SECONDS = BLOCK_MS / 1000
MAX_READS = 10_000


def _event(seq: int, name: str, data: dict[str, object] | None = None) -> StreamEvent:
    return StreamEvent(event_id=f"{seq}-0", event_type=name, data=data or {})


START = _event(1, "run.start", {"run_id": "r1"})
DELTA = _event(2, "delta", {"node_id": "answer", "text": "你好"})
END = _event(3, "run.end", {"status": "succeeded"})
AFTER_END = _event(4, "delta", {"node_id": "answer", "text": "不该转发"})

SYNTHESIZED = TerminalEvent(
    event_id="1700000000000-0",
    name=RunEventName.RUN_END,
    data=RunEndData(
        status="succeeded", answer="完整回答", usage=RunUsage(input_tokens=3), elapsed_ms=42
    ),
)


@dataclass
class ScriptedSource:
    """按顺序返回 batches；读完以后一直返回空。时钟每读一次走 READ_SECONDS 秒。"""

    batches: list[list[StreamEvent]] = field(default_factory=list)
    ending: TerminalEvent | None = None
    disconnect_after: int | None = None  # 第几次询问时报告断开（从 0 数）
    now: float = 0.0
    reads: list[tuple[str, int | None]] = field(default_factory=list)
    asked: int = 0
    ended_calls: int = 0

    async def read(self, cursor: str, block: int | None) -> list[StreamEvent]:
        self.reads.append((cursor, block))
        assert len(self.reads) < MAX_READS, "事件流没有按预期关闭"
        self.now += READ_SECONDS
        return self.batches.pop(0) if self.batches else []

    async def ended(self) -> TerminalEvent | None:
        self.ended_calls += 1
        return self.ending

    async def disconnected(self) -> bool:
        gone = self.disconnect_after is not None and self.asked >= self.disconnect_after
        self.asked += 1
        return gone

    def clock(self) -> float:
        return self.now

    def source(self) -> EventSource:
        return EventSource(
            read=self.read,
            ended=self.ended,
            disconnected=self.disconnected,
            block_ms=BLOCK_MS,
            clock=self.clock,
        )


async def _frames(scripted: ScriptedSource, last_event_id: str = STREAM_START_ID) -> list[str]:
    return [frame async for frame in stream_frames(scripted.source(), last_event_id=last_event_id)]


def _frame(event: StreamEvent) -> str:
    return format_event(event.event_id, event.event_type, event.data)


def test_frame_has_id_event_and_compact_json_data() -> None:
    frame = format_event("7-1", "delta", {"node_id": "answer", "text": "第一行\n第二行"})
    assert frame == 'id: 7-1\nevent: delta\ndata: {"node_id":"answer","text":"第一行\\n第二行"}\n\n'
    # id、事件名里的换行会拆坏帧：去掉
    assert format_event("7-1\r\n", "delta\n", {}) == "id: 7-1\nevent: delta\ndata: {}\n\n"


@pytest.mark.parametrize(
    ("header", "query", "expected"),
    [
        ("5-1", "3-0", "5-1"),
        (None, "3-0", "3-0"),
        ("", "3-0", "3-0"),
        (" 7-2 ", None, "7-2"),
        ("not-an-id", "3-0", STREAM_START_ID),
        (None, "1-0; DROP", STREAM_START_ID),
        (None, None, STREAM_START_ID),
    ],
)
def test_resume_point_prefers_header_then_query(
    header: str | None, query: str | None, expected: str
) -> None:
    assert resolve_last_event_id(header, query) == expected


async def test_forwards_events_and_closes_after_run_end() -> None:
    scripted = ScriptedSource(batches=[[START, DELTA], [END, AFTER_END]])
    frames = await _frames(scripted)
    assert frames == [_frame(START), _frame(DELTA), _frame(END)]
    # 第一次不阻塞（流可能早已过期），之后从最后一条之后阻塞读
    assert scripted.reads == [(STREAM_START_ID, None), ("2-0", BLOCK_MS)]


async def test_resumes_after_last_event_id() -> None:
    scripted = ScriptedSource(batches=[[END]])
    assert await _frames(scripted, last_event_id="2-0") == [_frame(END)]
    assert scripted.reads[0][0] == "2-0"


async def test_run_error_also_closes_the_stream() -> None:
    error = _event(5, "run.error", {"status": "failed", "code": "RUN_TIMEOUT"})
    scripted = ScriptedSource(batches=[[error, AFTER_END]])
    assert await _frames(scripted) == [_frame(error)]


async def test_pings_when_nothing_was_sent_for_15_seconds() -> None:
    quiet_reads = 13  # 32.5 秒没有事件
    scripted = ScriptedSource(batches=[[] for _ in range(quiet_reads)] + [[END]])
    frames = await _frames(scripted)
    assert frames == [PING_FRAME, PING_FRAME, _frame(END)]


async def test_expired_stream_gets_terminal_event_from_the_database() -> None:
    scripted = ScriptedSource(ending=SYNTHESIZED)
    frames = await _frames(scripted)
    assert frames == [
        format_event(SYNTHESIZED.event_id, "run.end", SYNTHESIZED.data.model_dump(mode="json"))
    ]
    assert frames[0].startswith("id: 1700000000000-0\nevent: run.end\n")
    # 合成之前再等一小会儿真正的终态事件
    assert scripted.reads == [(STREAM_START_ID, None), (STREAM_START_ID, TERMINAL_GRACE_MS)]


async def test_late_terminal_event_is_forwarded_instead_of_synthesized() -> None:
    scripted = ScriptedSource(batches=[[], [END]], ending=SYNTHESIZED)
    assert await _frames(scripted) == [_frame(END)]


async def test_database_is_checked_at_most_every_15_seconds() -> None:
    quiet_reads = 13
    scripted = ScriptedSource(batches=[[] for _ in range(quiet_reads)] + [[END]])
    await _frames(scripted)
    # 2.5 秒、17.5 秒、32.5 秒各查一次
    assert scripted.ended_calls == 3


async def test_idle_stream_closes_after_ten_minutes() -> None:
    scripted = ScriptedSource()
    frames = await _frames(scripted)
    assert frames
    assert set(frames) == {PING_FRAME}
    assert IDLE_CLOSE_SECONDS <= scripted.now < IDLE_CLOSE_SECONDS + READ_SECONDS


async def test_stops_reading_once_the_client_is_gone() -> None:
    gone = ScriptedSource(batches=[[START]], disconnect_after=0)
    assert await _frames(gone) == []
    assert gone.reads == []
    later = ScriptedSource(batches=[[START], [DELTA]], disconnect_after=1)
    assert await _frames(later) == [_frame(START)]
    assert len(later.reads) == 1


@pytest.mark.parametrize(("socket_timeout", "expected"), [(5.0, 2500), (10.0, 3000), (0.5, 250)])
def test_read_block_is_shorter_than_redis_socket_timeout(
    test_settings: Settings, socket_timeout: float, expected: int
) -> None:
    settings = test_settings.model_copy(update={"redis_socket_timeout_seconds": socket_timeout})
    assert read_block_ms(settings) == expected
