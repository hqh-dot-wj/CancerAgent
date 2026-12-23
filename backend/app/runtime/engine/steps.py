"""步骤的缓冲写入（docs/design/agent-v1.md 第 11.4、14.5 节）。

- 节点开始、结束时，引擎把步骤交给缓冲区，按步骤 id 合并，同一步骤只写最后的状态；
  每 0.5 秒批量写一次（INSERT … ON CONFLICT DO UPDATE），暂停、结束时立即写。
  一次运行不会为每个节点单独开事务，也符合「循环里不逐条做 I/O」。
- 写失败的行放回缓冲区，下一轮再写；期间同一步骤有了新状态，以新的为准。
- input、output、detail 各自序列化后不超过 runtime_step_io_max_bytes，超出时存成
  {"_truncated": true, "_text": 截断的 JSON 文本}：输出名、引用都不以下划线开头，不会撞名。
  detail 先截短里面的长文本，还放不下才这样存。库里的 detail 只用来显示，恢复不读它。
- usage 存成 {input_tokens, output_tokens, cost_cny, models}。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import null
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.utils.json_util import dumps_str
from app.runtime.engine.context import StepUsage
from app.runtime.engine.publisher import cut_utf8
from app.runtime.enums import StepStatus
from app.runtime.json_values import storable_json
from app.runtime.tables import RunStepTable

__all__ = [
    "FLUSH_INTERVAL_SECONDS",
    "TRUNCATED_KEY",
    "TRUNCATED_TEXT_KEY",
    "StepBuffer",
    "StepRecord",
    "StepSink",
    "clip_detail",
    "clip_json",
    "is_truncated",
    "usage_json",
]

FLUSH_INTERVAL_SECONDS = 0.5
# 一条 INSERT 最多写这么多行：PostgreSQL 一条语句最多 65535 个绑定参数，每行十几列
FLUSH_BATCH_ROWS = 500
TRUNCATED_KEY = "_truncated"
TRUNCATED_TEXT_KEY = "_text"
# 详情放不下时，里面的长文本一次次截短一半；短到这么多字还放不下，就不再试
DETAIL_TEXT_MIN_CHARS = 100
# 结束后会变的列；id、run_id、node_id、started_at 这些开始时就定了
_UPDATED_COLUMNS = (
    "status",
    "attempt",
    "input",
    "output",
    "detail",
    "error_code",
    "error_message",
    "usage",
    "ended_at",
)


@dataclass(slots=True)
class StepRecord:
    """一个步骤此刻的状态：引擎改完字段再交给缓冲区。"""

    id: uuid.UUID
    run_id: uuid.UUID
    node_id: str
    node_type: str
    status: StepStatus
    started_at: datetime
    attempt: int = 1
    parent_step_id: uuid.UUID | None = None
    iteration_index: int | None = None
    ended_at: datetime | None = None
    input: Mapping[str, Any] | None = None
    output: Mapping[str, Any] | None = None
    detail: Mapping[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    usage: StepUsage | None = None


class StepSink(Protocol):
    """引擎只管把步骤交出去；单元测试用内存里的替身。"""

    def put(self, record: StepRecord) -> None: ...


def clip_json(value: Mapping[str, Any] | None, max_bytes: int) -> Any:
    """转成能存进 JSONB 的值，超长时换成截断标记。认不出的类型按字符串存，NUL、孤立的代理字符换成
    U+FFFD，免得整批写入失败。"""
    if value is None:
        return null()
    kept = storable_json(value)
    try:
        text = dumps_str(kept)
    except TypeError:
        text = json.dumps(kept, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(text.encode("utf-8")) <= max_bytes:
        return json.loads(text)
    return {TRUNCATED_KEY: True, TRUNCATED_TEXT_KEY: cut_utf8(text, max_bytes)}


def is_truncated(stored: Any) -> bool:
    """库里存的 input、output 是不是截断过（步骤接口的 input_truncated、output_truncated）。"""
    return isinstance(stored, dict) and stored.get(TRUNCATED_KEY) is True


def _shortened(value: Any, max_chars: int) -> Any:
    """把里面的长文本截短；旁边记着截没截过的（如 stdout 的 stdout_truncated、args 的
    args_truncated）一起改成真。"""
    if isinstance(value, str):
        return value if len(value) <= max_chars else f"{value[:max_chars]}…"
    if isinstance(value, Mapping):
        items = {key: _shortened(item, max_chars) for key, item in value.items()}
        kept = [(key, item) for key, item in value.items() if isinstance(item, str | list)]
        flags = [f"{key}_truncated" for key, item in kept if items[key] != item]
        return items | {flag: True for flag in flags if flag in items}
    if isinstance(value, list | tuple):
        return [_shortened(item, max_chars) for item in value]
    return value


def clip_detail(value: Mapping[str, Any] | None, max_bytes: int) -> Any:
    """详情里每次调用占一项，整个换成截断标记，就哪一次的状态、退出码都看不到了：先截短长文本。"""
    stored, max_chars = clip_json(value, max_bytes), max_bytes
    while is_truncated(stored) and max_chars > DETAIL_TEXT_MIN_CHARS:
        max_chars //= 2
        stored = clip_json(_shortened(value, max_chars), max_bytes)
    return stored


def usage_json(usage: StepUsage | None) -> Any:
    if usage is None:
        return null()
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cost_cny": usage.cost_cny,
        "models": list(usage.models),
    }


class StepBuffer:
    """一次运行的步骤缓冲区。put 是同步的，flush 自己开短会话写库。"""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], *, max_io_bytes: int
    ) -> None:
        self._session_factory = session_factory
        self._max_io_bytes = max_io_bytes
        self._pending: dict[uuid.UUID, dict[str, Any]] = {}
        self._writing = asyncio.Lock()

    @property
    def pending(self) -> int:
        return len(self._pending)

    def put(self, record: StepRecord) -> None:
        self._pending[record.id] = self._row(record)

    async def flush(self) -> None:
        """把缓冲的步骤全部写进库；失败时抛出，没写成的行留在缓冲区里。"""
        async with self._writing:
            while self._pending:
                batch = self._take()
                try:
                    await self._write(batch)
                except Exception:
                    self._restore(batch)
                    raise

    def _take(self) -> list[dict[str, Any]]:
        keys = list(self._pending)[:FLUSH_BATCH_ROWS]
        return [self._pending.pop(key) for key in keys]

    def _restore(self, batch: list[dict[str, Any]]) -> None:
        for row in batch:
            self._pending.setdefault(row["id"], row)

    async def _write(self, rows: list[dict[str, Any]]) -> None:
        inserted = pg_insert(RunStepTable).values(rows)
        stmt = inserted.on_conflict_do_update(
            index_elements=[RunStepTable.id],
            set_={name: inserted.excluded[name] for name in _UPDATED_COLUMNS},
        )
        async with self._session_factory() as session:
            await session.execute(stmt)
            await session.commit()

    def _row(self, record: StepRecord) -> dict[str, Any]:
        limit = self._max_io_bytes
        return {
            "id": record.id,
            "run_id": record.run_id,
            "node_id": record.node_id,
            "node_type": record.node_type,
            "parent_step_id": record.parent_step_id,
            "iteration_index": record.iteration_index,
            "attempt": record.attempt,
            "status": record.status.value,
            "input": clip_json(record.input, limit),
            "output": clip_json(record.output, limit),
            "detail": clip_detail(record.detail, limit),
            "error_code": record.error_code,
            "error_message": record.error_message,
            "usage": usage_json(record.usage),
            "started_at": record.started_at,
            "ended_at": record.ended_at,
        }
