"""模型给的函数参数（docs/design/agent-v1.md 第 15.1 节，架构文档 9.4）：解析，和历史里的那一份。

- 空串当作没有参数。不是 JSON 对象的，里面有 NUL、孤立的代理字符或者套得太深的
  （runtime/json_values.py），不发出调用，按 TOOL_ARGUMENTS_INVALID 交回模型，事件和详情里显示原文；
- 模型的这条回复留在对话历史里，后面每次调模型都带着，暂停时一起存进库。参数里的那两类字符要换掉
  （history_message），否则下一次调模型就出错，说明也就交不回去。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from app.model_hub.domain import CanonicalMessage, ContentPart, ToolCallPart
from app.runtime.json_values import arguments_problem, storable, storable_json

__all__ = ["NOT_AN_OBJECT_MESSAGE", "GivenArguments", "history_message", "parse_arguments"]

NOT_AN_OBJECT_MESSAGE = "参数不是 JSON 对象"


@dataclass(frozen=True, slots=True)
class GivenArguments:
    """raw 是模型给的原文；不是 JSON 对象时 values 是空的。problem 不为空的不能拿去调用。"""

    raw: str
    values: Mapping[str, Any]
    problem: str | None = None

    @property
    def shown(self) -> Any:
        """事件和详情里显示的：不能拿去调用的给原文。"""
        return dict(self.values) if self.problem is None else self.raw


def parse_arguments(raw: str) -> GivenArguments:
    if not raw.strip():
        return GivenArguments(raw, {})
    try:
        values = json.loads(raw)
    except (ValueError, RecursionError):
        values = None
    if not isinstance(values, dict):
        return GivenArguments(raw, {}, NOT_AN_OBJECT_MESSAGE)
    return GivenArguments(raw, values, arguments_problem(values))


def _storable_text(raw: str) -> str:
    """参数的原文，转义写出来的也换；没有要换的原样返回。"""
    try:
        value = json.loads(raw)
        kept = storable_json(value)
        return raw if kept is value else json.dumps(kept, ensure_ascii=False)
    except (ValueError, RecursionError):
        return storable(raw)


def _kept(part: ContentPart) -> ContentPart:
    if not isinstance(part, ToolCallPart):
        return part
    return replace(part, arguments_json=_storable_text(part.arguments_json))


def history_message(message: CanonicalMessage) -> CanonicalMessage:
    """要调函数的回复，留在对话历史里的那一份。"""
    return replace(message, parts=tuple(_kept(part) for part in message.parts))
