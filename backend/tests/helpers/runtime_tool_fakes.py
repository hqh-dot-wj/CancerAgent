"""工具节点、HTTP 请求节点、带工具的智能体节点测试用的替身和造数据的函数（R4c）。

- recorded()：造 RunMeta.bindings，即快照里记的绑定：每项操作的函数名按 toolhub_fakes.operation()
  的写法取「绑定 ID__操作名」，确认策略按 confirm 给。
- RecordingToolhub：在 FakeToolhub 上多记 describe_bindings 的调用。
- StaleToolhub：前几次描述给旧的，调用一直按现在的把关：取完描述以后，工具升级了、绑定改了设置。
- failed_result()、http_failure()：造失败的工具结果和 HTTP 结果
  （toolhub_fakes 里只有成功的 HTTP 结果）。
- round_trip()：resume_data 经 JSON 存取一遍，模拟存进 run.state 以后在另一个进程里恢复。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.agent.dsl import SnapshotBinding, SnapshotBindingOperation
from app.toolhub.service import (
    HttpCallResult,
    OperationDescriptor,
    SkillDescriptor,
    ToolCallResult,
)
from tests.helpers.toolhub_fakes import FakeToolhub

# JSON 文本里的 NUL；前面多一个反斜杠的是「\\u0000」这几个字，不算
_NUL = re.compile(r"(?<!\\)(?:\\\\)*\\u0000")


def function_name(binding_id: str, operation: str) -> str:
    """同 toolhub_fakes.operation() 造的函数名。"""
    return f"{binding_id}__{operation}"


def recorded(
    binding_id: str, operations: Iterable[str], *, confirm: Iterable[str] = ()
) -> dict[str, SnapshotBinding]:
    """快照里的一个绑定：operations 是发布时暴露的操作，confirm 里的发布时记为需要确认。"""
    needs = set(confirm)
    items = [
        SnapshotBindingOperation(
            operation=name,
            function_name=function_name(binding_id, name),
            requires_confirmation=name in needs,
        )
        for name in operations
    ]
    return {binding_id: SnapshotBinding(operations=items)}


@dataclass
class RecordingToolhub(FakeToolhub):
    """多记一份 describe_bindings 的调用：(agent_id, binding_ids)。"""

    described: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        self.described.append((agent_id, tuple(binding_ids)))
        return await super().describe_bindings(agent_id, binding_ids)


@dataclass
class StaleToolhub(RecordingToolhub):
    """stale_bindings、stale_skills 按顺序各给一次，用完以后按 bindings、skills 给。"""

    stale_bindings: list[Mapping[str, tuple[OperationDescriptor, ...]]] = field(
        default_factory=list
    )
    stale_skills: list[Mapping[str, SkillDescriptor]] = field(default_factory=list)

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        current = await super().describe_bindings(agent_id, binding_ids)
        return self.stale_bindings.pop(0) if self.stale_bindings else current

    async def describe_skills(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, SkillDescriptor]:
        current = await super().describe_skills(agent_id, binding_ids)
        return self.stale_skills.pop(0) if self.stale_skills else current


def failed_result(
    error_code: str | None,
    *,
    status: Literal["failed", "timeout"] = "failed",
    text: str = "",
    message: str | None = None,
) -> ToolCallResult:
    return ToolCallResult(
        status=status,
        text=text,
        data=None,
        error_code=error_code,
        error_message=message,
        elapsed_ms=7,
        truncated=False,
    )


def http_failure(
    error_code: str | None,
    *,
    status: Literal["failed", "timeout"] = "failed",
    message: str | None = None,
) -> HttpCallResult:
    return HttpCallResult(
        status=status,
        status_code=None,
        headers={},
        body="",
        json=None,
        error_code=error_code,
        error_message=message,
        elapsed_ms=9,
    )


def round_trip(data: Mapping[str, Any] | None) -> dict[str, Any]:
    """resume_data 必须能存进 JSONB：经 JSON 存取一遍，拿回来的才交给 resume。

    JSONB 不收 NUL；孤立的代理字符编不成 UTF-8，encode 就会抛错。
    """
    assert data is not None
    text = json.dumps(data, ensure_ascii=False, allow_nan=False)
    assert _NUL.search(text) is None
    loaded: dict[str, Any] = json.loads(text.encode("utf-8"))
    return loaded
