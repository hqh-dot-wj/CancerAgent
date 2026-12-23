"""runtime 测试用的 ToolhubService 替身（docs/design/agent-v1.md 第 7 节）。

- UnusedToolhub：不该调工具的测试用它占位，调到就失败；
- FakeToolhub：按绑定给出操作，按 (binding_id, operation) 给出调用结果，
  HTTP 请求和代码执行按顺序给出结果，每次调用都记下来；没配结果的调用返回成功的空结果。
  各组可以往里加需要的能力。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.iam.principal import Principal
from app.toolhub.service import (
    BindingIssue,
    CodeCall,
    CodeCallResult,
    HttpCall,
    HttpCallResult,
    OperationDescriptor,
    StreamText,
    ToolCallContext,
    ToolCallResult,
)

DEFAULT_TIMEOUT_MS = 30000


class UnusedToolhub:
    """不该调工具的测试用它占位。"""

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        raise AssertionError("这个测试不该调用 toolhub")

    async def check_bindings(
        self, agent_id: str, refs: Sequence[tuple[str, str | None]], principal: Principal
    ) -> list[BindingIssue]:
        raise AssertionError("这个测试不该调用 toolhub")

    async def call_operation(
        self, binding_id: str, operation: str, arguments: Mapping[str, Any], ctx: ToolCallContext
    ) -> ToolCallResult:
        raise AssertionError("这个测试不该调用 toolhub")

    async def check_http_target(
        self, url: str, *, agent_id: str | None = None, credential_id: str | None = None
    ) -> str | None:
        raise AssertionError("这个测试不该调用 toolhub")

    async def http_request(self, call: HttpCall, ctx: ToolCallContext) -> HttpCallResult:
        raise AssertionError("这个测试不该调用 toolhub")

    async def run_code(self, call: CodeCall, ctx: ToolCallContext) -> CodeCallResult:
        raise AssertionError("这个测试不该调用 toolhub")


def operation(
    binding_id: str,
    name: str,
    *,
    side_effect: bool = False,
    requires_confirmation: bool | None = None,
    input_schema: Mapping[str, Any] | None = None,
    output_schema: Mapping[str, Any] | None = None,
    tool_name: str = "",
) -> OperationDescriptor:
    """造一个可调用的操作；函数名按 别名__操作 的写法取 binding_id 当别名。"""
    confirm = side_effect if requires_confirmation is None else requires_confirmation
    return OperationDescriptor(
        binding_id=binding_id,
        operation=name,
        function_name=f"{binding_id}__{name}",
        title=name,
        description=f"{name} 的说明",
        input_schema=input_schema or {"type": "object", "properties": {}},
        output_schema=output_schema,
        side_effect=side_effect,
        requires_confirmation=confirm,
        timeout_ms=DEFAULT_TIMEOUT_MS,
        tool_name=tool_name,
    )


def tool_result(
    text: str = "",
    *,
    data: Mapping[str, Any] | None = None,
    status: Literal["succeeded", "failed", "timeout"] = "succeeded",
    error_code: str | None = None,
) -> ToolCallResult:
    return ToolCallResult(
        status=status,
        text=text,
        data=data,
        error_code=error_code,
        error_message=error_code,
        elapsed_ms=1,
        truncated=False,
    )


def http_result(
    status_code: int = 200, *, body: str = "", json: Mapping[str, Any] | None = None
) -> HttpCallResult:
    return HttpCallResult(
        status="succeeded",
        status_code=status_code,
        headers={"content-type": "application/json" if json is not None else "text/plain"},
        body=body,
        json=json,
        error_code=None,
        error_message=None,
        elapsed_ms=1,
    )


@dataclass
class FakeToolhub:
    bindings: dict[str, tuple[OperationDescriptor, ...]] = field(default_factory=dict)
    issues: list[BindingIssue] = field(default_factory=list)
    results: dict[tuple[str, str], ToolCallResult] = field(default_factory=dict)
    http_results: list[HttpCallResult] = field(default_factory=list)
    http_target_code: str | None = None
    calls: list[tuple[str, str, dict[str, Any], ToolCallContext]] = field(default_factory=list)
    http_calls: list[tuple[HttpCall, ToolCallContext]] = field(default_factory=list)
    code_results: list[CodeCallResult] = field(default_factory=list)
    code_calls: list[tuple[CodeCall, ToolCallContext]] = field(default_factory=list)

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        return {key: self.bindings[key] for key in binding_ids if key in self.bindings}

    async def check_bindings(
        self, agent_id: str, refs: Sequence[tuple[str, str | None]], principal: Principal
    ) -> list[BindingIssue]:
        return list(self.issues)

    async def call_operation(
        self, binding_id: str, operation: str, arguments: Mapping[str, Any], ctx: ToolCallContext
    ) -> ToolCallResult:
        self.calls.append((binding_id, operation, dict(arguments), ctx))
        return self.results.get((binding_id, operation), tool_result())

    async def check_http_target(
        self, url: str, *, agent_id: str | None = None, credential_id: str | None = None
    ) -> str | None:
        return self.http_target_code

    async def http_request(self, call: HttpCall, ctx: ToolCallContext) -> HttpCallResult:
        self.http_calls.append((call, ctx))
        return self.http_results.pop(0) if self.http_results else http_result()

    async def run_code(self, call: CodeCall, ctx: ToolCallContext) -> CodeCallResult:
        self.code_calls.append((call, ctx))
        return self.code_results.pop(0) if self.code_results else code_result()


def stream_text(text: str = "", *, truncated: bool = False) -> StreamText:
    return StreamText(text=text, truncated=truncated, total_bytes=len(text.encode("utf-8")))


def code_result(
    output: Mapping[str, Any] | None = None,
    *,
    status: Literal["succeeded", "failed", "timeout"] = "succeeded",
    error_code: str | None = None,
    error_message: str | None = None,
    traceback: str | None = None,
    stdout: str = "",
    stderr: str = "",
) -> CodeCallResult:
    """代码执行的结果；默认成功，返回空对象。"""
    return CodeCallResult(
        status=status,
        output={} if output is None and status == "succeeded" else output,
        error_code=error_code,
        error_message=error_message,
        traceback=traceback,
        stdout=stream_text(stdout),
        stderr=stream_text(stderr),
        elapsed_ms=1,
    )
