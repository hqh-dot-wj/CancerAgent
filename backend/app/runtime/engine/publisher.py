"""发运行事件（docs/design/agent-v1.md 第 6.1、14.5 节）和截断预览。

- 事件不经过步骤缓冲，立即写进 Redis Stream；一次运行的事件按调用顺序写，
  几个节点并行时也不会乱序（回复节点的 delta 尤其要保序）。
- 写入失败只记日志：结果在库里，客户端能按运行详情补齐；不能因为推送失败让运行失败。
- *_preview 是截断后的值：字符串截到 2000 字符，对象序列化后超过 4 KiB 时换成截断的 JSON 文本。
  预览的内容来自模型和工具，不能因为里面有存不下的字符、套得太深就让运行失败。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

from app.core.redis import RunEventStream
from app.runtime.engine.events import (
    EVENT_DATA_MODELS,
    PREVIEW_MAX_BYTES,
    PREVIEW_MAX_CHARS,
    EventModel,
    RunEventName,
)
from app.runtime.engine.pool import encode_json
from app.runtime.json_values import storable, storable_json, too_deep

__all__ = ["EventPublisher", "cut_utf8", "outputs_preview", "preview"]

logger = logging.getLogger("app.runtime.engine")


def cut_utf8(text: str, max_bytes: int) -> str:
    """按 UTF-8 字节截断，不切开多字节字符；NUL、孤立的代理字符换成 U+FFFD。"""
    kept = storable(text)
    data = kept.encode("utf-8")
    if len(data) <= max_bytes:
        return kept
    return data[:max_bytes].decode("utf-8", errors="ignore")


def preview(value: Any) -> Any:
    """字符串截到 PREVIEW_MAX_CHARS 个字符；对象、数组序列化后不超过 PREVIEW_MAX_BYTES 就原样给，
    超了给截断的 JSON 文本。完整值从步骤接口取。

    不抛错：NUL、孤立的代理字符换成 U+FFFD，套得太深的也给 JSON 文本，转不成 JSON 的给 null。
    """
    if isinstance(value, str):
        return storable(value[:PREVIEW_MAX_CHARS])
    if not isinstance(value, dict | list | tuple):
        return value
    shown = storable_json(value)
    try:
        text = encode_json(shown)
    except (TypeError, ValueError, RecursionError):
        return None
    if too_deep(shown) or len(text.encode("utf-8")) > PREVIEW_MAX_BYTES:
        return cut_utf8(text, PREVIEW_MAX_BYTES)
    return shown


def outputs_preview(outputs: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """节点输出的预览：每个输出各自截断，保留输出名，画布上按名字显示。"""
    if not outputs:
        return None
    return {name: preview(value) for name, value in outputs.items()}


class EventPublisher:
    """一次运行的事件出口。"""

    def __init__(self, events: RunEventStream, run_id: str) -> None:
        self._events = events
        self._run_id = run_id
        # asyncio.Lock 按先来后到放行：先调用的先写进流
        self._order = asyncio.Lock()

    @property
    def run_id(self) -> str:
        return self._run_id

    async def publish(self, event: RunEventName, data: EventModel) -> None:
        """事件名和 data 的模型对不上是程序错误，直接抛 TypeError，不写进流。"""
        expected = EVENT_DATA_MODELS[event]
        if not isinstance(data, expected):
            raise TypeError(f"事件 {event.value} 的 data 应为 {expected.__name__}")
        payload = data.model_dump(mode="json")
        async with self._order:
            try:
                await self._events.publish(self._run_id, event.value, payload)
            except Exception:
                logger.warning(
                    "运行事件写入失败：run=%s event=%s", self._run_id, event.value, exc_info=True
                )

    async def expire(self) -> None:
        """运行结束：事件流过一段时间后过期（SSE 端点按库里的结果合成终态事件）。"""
        try:
            await self._events.expire_stream(self._run_id)
        except Exception:
            logger.warning("设置事件流过期失败：run=%s", self._run_id, exc_info=True)
