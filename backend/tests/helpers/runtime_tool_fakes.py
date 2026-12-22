"""工具节点、HTTP 请求节点、带工具的智能体节点测试用的替身和造数据的函数（R4c）。

- recorded()：造 RunMeta.bindings，即快照里记的绑定：每项操作的函数名按 toolhub_fakes.operation()
  的写法取「绑定 ID__操作名」，确认策略按 confirm 给。
- RecordingToolhub：在 FakeToolhub 上多记 describe_bindings 的调用。
- failed_result()、http_failure()：造失败的工具结果和 HTTP 结果
  （toolhub_fakes 里只有成功的 HTTP 结果）。
- round_trip()：resume_data 经 JSON 存取一遍，模拟存进 run.state 以后在另一个进程里恢复。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.agent.dsl import SnapshotBinding, SnapshotBindingOperation
from app.toolhub.service import HttpCallResult, OperationDescriptor, ToolCallResult
from tests.helpers.toolhub_fakes import FakeToolhub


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
    """resume_data 必须能存进 JSONB：经 JSON 存取一遍，拿回来的才交给 resume。"""
    assert data is not None
    loaded: dict[str, Any] = json.loads(json.dumps(data, ensure_ascii=False, allow_nan=False))
    return loaded
