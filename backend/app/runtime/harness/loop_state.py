"""智能体节点暂停时交出的循环状态（docs/design/agent-v1.md 第 14.7、15.1、26 节）。

resume_data 存进 run.state 的 JSONB，可能在另一个进程里恢复，所以只放 JSON 值：

    {
      "messages": [消息, …],     # 到这一轮模型的回复为止，含 assistant 要调工具的那一条
      "steps": 已调模型的次数,
      "calls": 模型发起的工具调用次数（含没提供的函数）,
      "texts": [各步的文本, …],    # 输出的 text 是它们拼起来
      "citations": [引用, …],
      "facts": {…},               # detail 里 harness、steps、tool_calls 以外的项
      "log": {"steps": [每次调模型的详情, …], "total": 用量 | null},
      "tool_calls": [detail.tool_calls 的各项, …],
      "turn": [{"message": 消息} | {"pending": 等确认的调用}, …]   # 这一轮还没交回模型的结果
    }

消息是 {"role", "parts": [{"type": text | image | thinking | tool_call | tool_result, 各字段}]}；
思考的签名、工具调用的 thought_signature 原样保留，多轮工具调用要靠它们续上。
用量是 {input_tokens, output_tokens, cost_cny, models}，恢复后接着加，暂停前的部分不再计入整次运行。
等确认的调用是 {item_id, tool_call_id（模型给的 id）, call（runtime/tool_calls.py 的 Invocation）,
record（它在 tool_calls 里的下标）}。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from types import MappingProxyType
from typing import Any

from app.model_hub.domain import (
    CanonicalMessage,
    ContentPart,
    ImagePart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
)
from app.runtime.engine.context import StepUsage
from app.runtime.harness.calls import CallLog
from app.runtime.tool_calls import Invocation

__all__ = [
    "LoopState",
    "PendingCall",
    "TurnSlot",
    "message_from_state",
    "message_state",
    "usage_from_state",
    "usage_state",
]

_PART_TYPES: Mapping[str, Callable[..., ContentPart]] = MappingProxyType(
    {
        "text": TextPart,
        "image": ImagePart,
        "thinking": ThinkingPart,
        "tool_call": ToolCallPart,
        "tool_result": ToolResultPart,
    }
)
_PART_TAGS: Mapping[type[Any], str] = MappingProxyType(
    {
        TextPart: "text",
        ImagePart: "image",
        ThinkingPart: "thinking",
        ToolCallPart: "tool_call",
        ToolResultPart: "tool_result",
    }
)
_TYPE = "type"
_MESSAGE = "message"
_PENDING = "pending"


def _part_state(part: ContentPart) -> dict[str, Any]:
    return {_TYPE: _PART_TAGS[type(part)], **asdict(part)}


def _part_from_state(raw: Mapping[str, Any]) -> ContentPart:
    values = dict(raw)
    return _PART_TYPES[str(values.pop(_TYPE))](**values)


def message_state(message: CanonicalMessage) -> dict[str, Any]:
    return {"role": message.role, "parts": [_part_state(part) for part in message.parts]}


def message_from_state(raw: Mapping[str, Any]) -> CanonicalMessage:
    parts = tuple(_part_from_state(part) for part in raw["parts"])
    return CanonicalMessage(role=raw["role"], parts=parts)


def usage_state(usage: StepUsage | None) -> dict[str, Any] | None:
    if usage is None:
        return None
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cost_cny": usage.cost_cny,
        "models": list(usage.models),
    }


def usage_from_state(raw: Mapping[str, Any] | None) -> StepUsage | None:
    if raw is None:
        return None
    return StepUsage(
        input_tokens=int(raw["input_tokens"]),
        output_tokens=int(raw["output_tokens"]),
        cost_cny=float(raw["cost_cny"]),
        models=tuple(str(model) for model in raw["models"]),
    )


@dataclass(frozen=True, slots=True)
class PendingCall:
    """这一轮里等确认的一次调用。

    tool_call_id 是模型给的 id，交回的结果要对上它；call.call_id 是节点里唯一的那个，
    事件和幂等键用它。record 是它在 detail.tool_calls 里的下标，处理后原地改成最终结果。
    """

    item_id: str
    tool_call_id: str
    call: Invocation
    record: int

    def to_state(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "tool_call_id": self.tool_call_id,
            "call": self.call.to_state(),
            "record": self.record,
        }

    @classmethod
    def from_state(cls, raw: Mapping[str, Any]) -> PendingCall:
        return cls(
            item_id=str(raw["item_id"]),
            tool_call_id=str(raw["tool_call_id"]),
            call=Invocation.from_state(raw["call"]),
            record=int(raw["record"]),
        )


# 这一轮里的一次调用：已经有结果的是交回模型的消息，等确认的是调用本身
TurnSlot = CanonicalMessage | PendingCall


def _slot_state(slot: TurnSlot) -> dict[str, Any]:
    if isinstance(slot, PendingCall):
        return {_PENDING: slot.to_state()}
    return {_MESSAGE: message_state(slot)}


def _slot_from_state(raw: Mapping[str, Any]) -> TurnSlot:
    if _PENDING in raw:
        return PendingCall.from_state(raw[_PENDING])
    return message_from_state(raw[_MESSAGE])


@dataclass
class LoopState:
    """一次执行里循环的状态。暂停时整个交出去，恢复时原样拿回来接着跑。"""

    messages: list[CanonicalMessage] = field(default_factory=list)
    steps: int = 0
    calls: int = 0
    texts: list[str] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)
    log: CallLog = field(default_factory=CallLog)
    records: list[dict[str, Any]] = field(default_factory=list)
    turn: list[TurnSlot] = field(default_factory=list)

    def to_state(self) -> dict[str, Any]:
        return {
            "messages": [message_state(message) for message in self.messages],
            "steps": self.steps,
            "calls": self.calls,
            "texts": list(self.texts),
            "citations": list(self.citations),
            "facts": dict(self.facts),
            "log": {"steps": list(self.log.steps), "total": usage_state(self.log.total)},
            "tool_calls": list(self.records),
            "turn": [_slot_state(slot) for slot in self.turn],
        }

    @classmethod
    def from_state(cls, raw: Mapping[str, Any]) -> LoopState:
        """结构不对（不是这一版存下的）时抛 KeyError、TypeError，由引擎记成 INTERNAL_ERROR。"""
        log = raw["log"]
        return cls(
            messages=[message_from_state(message) for message in raw["messages"]],
            steps=int(raw["steps"]),
            calls=int(raw["calls"]),
            texts=[str(text) for text in raw["texts"]],
            citations=[dict(item) for item in raw["citations"]],
            facts=dict(raw["facts"]),
            log=CallLog(
                steps=[dict(step) for step in log["steps"]], total=usage_from_state(log["total"])
            ),
            records=[dict(item) for item in raw["tool_calls"]],
            turn=[_slot_from_state(slot) for slot in raw["turn"]],
        )
