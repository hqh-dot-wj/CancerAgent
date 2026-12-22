"""MCP 客户端（B1）和执行侧（B2）之间的约定（docs/design/toolhub-v1.md 4.2–4.5、8.4）。

B2 的 call_operation 做完取数、参数校验、限流、并发、熔断、解密凭据、校验地址以后，组一个
McpEndpoint 和 McpToolCall 交给 McpCaller.call_tool；B1 的连接池负责连接、会话失效后重建、
HeaderMismatch 后重发、超时、结果转换（4.4）、错误映射（4.5）和脱敏。

B1 不写库：last_call_error、排同步、审计、指标都由 B2 按返回的 failure、resync 处理。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from app.toolhub.execution.egress import CheckedTarget
from app.toolhub.service import ToolCallResult

__all__ = ["McpCallOutcome", "McpCaller", "McpEndpoint", "McpFailure", "McpToolCall"]

# 失败的类别：connection、server、timeout 计入熔断（4.3），auth 要写 last_call_error（4.5）
McpFailure = Literal[
    "connection",  # 连不上、TLS 失败、代理拒绝
    "server",  # 5xx
    "timeout",
    "auth",  # 401、403
    "protocol",  # 响应格式不对、未知工具、-32602、连续两次 HeaderMismatch
    "tool",  # isError: true
    "input_required",  # 服务要求额外输入，平台不支持
    "too_large",  # 响应体超过 8 MiB，或 SSE 单个事件超过 4 MiB
    "output_invalid",  # 结构化结果不符合 outputSchema
]


@dataclass(frozen=True, slots=True)
class McpEndpoint:
    """连一个 MCP 服务要的东西，都是解密后的；不要打进日志。"""

    tool_id: str
    tool_version: int  # 工具的配置版本：变了旧连接自然不再被用到（4.2）
    server_url: str  # 完整地址，可能含密钥
    auth_headers: tuple[tuple[str, str], ...]  # 认证请求头（3.2）
    credential_fingerprint: str  # 连接池的键之一，见 execution/secrets.py
    protocol_version: str | None  # 工具上存的；None 表示还不知道（mode="auto"）
    server_discovery: Mapping[str, Any] | None  # 2026-07-28 的服务，作为 prior_discover
    target: CheckedTarget  # 校验过的地址；直连（只限开发环境）时钉住其中的 IP
    secrets: tuple[str, ...]  # 这次用到的密钥：结果、错误信息里换成 ***REDACTED***


@dataclass(frozen=True, slots=True)
class McpToolCall:
    name: str  # 服务上的 tool name
    arguments: Mapping[str, Any]  # 已按 inputSchema 校验
    idempotency_key: str  # 放进 _meta["agent-platform/idempotency-key"]
    read_timeout_seconds: float  # 已按 4.3 取过最小值；外层再套多 1 秒的 asyncio.timeout
    output_schema: Mapping[str, Any] | None  # 复核过的 outputSchema（没包装的）；有时校验结构化结果
    side_effect: bool  # 没有副作用时，请求发出之前连接就失败了可以重试一次


@dataclass(frozen=True, slots=True)
class McpCallOutcome:
    result: ToolCallResult  # 已转换、已脱敏；error_code 只取 4.5 表里的几种
    failure: McpFailure | None = None  # None 表示成功（含截断）
    resync: bool = False  # 未知工具、-32602、连续两次 HeaderMismatch：调用方排一次同步


class McpCaller(Protocol):
    async def call_tool(self, endpoint: McpEndpoint, call: McpToolCall) -> McpCallOutcome:
        """不抛业务异常；取消时把 CancelledError 原样抛出去。"""
        ...
