"""HTTP 请求节点的执行器（docs/design/agent-v1.md 第 3.3、26 节，toolhub-v1.md 5.4、8.6）。

渲染和按位置编码在 http_render.py；渲染好的请求组成 HttpCall 交给 ctx.toolhub.http_request，
call_id 固定为 "node"，超时由 toolhub 取节点的 timeout_ms 和整次运行剩余时间的较小值。

- 拿到响应就成功（含非 2xx），输出 status_code、headers、body、json。
- 失败、超时按 toolhub 的错误码失败：HTTP_FAILED、HTTP_TARGET_NOT_ALLOWED、REPUBLISH_REQUIRED；
  超时和没给错误码的按 HTTP_FAILED（第 9.2 节）。
- 不发 tool.call、tool.result。detail.http 记 method、url、status_code、elapsed_ms；
  url 用 url_hint（去掉查询串和片段，长路径段换成「…」），请求头和请求体不记。
- 不会暂停。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from app.agent.dsl import HttpRequestConfig
from app.runtime.engine.context import (
    TOOL_NODE_CALL_ID,
    NodeContext,
    NodeExecutionError,
    NodeOutcome,
    NonPausingExecutor,
    PlannedNode,
    failed,
)
from app.runtime.enums import RunErrorCode
from app.runtime.harness.calls import node_config
from app.runtime.nodes.http_render import http_call
from app.toolhub.service import HttpCall, HttpCallResult, url_hint

__all__ = ["HttpRequestExecutor"]

_ERRORS: Mapping[str, RunErrorCode] = MappingProxyType(
    {
        code.value: code
        for code in (
            RunErrorCode.HTTP_FAILED,
            RunErrorCode.HTTP_TARGET_NOT_ALLOWED,
            RunErrorCode.REPUBLISH_REQUIRED,
        )
    }
)
_TIMEOUT_MESSAGE = "HTTP 请求超时"
_FAILED_MESSAGE = "HTTP 请求失败"


def _detail(call: HttpCall, result: HttpCallResult) -> dict[str, Any]:
    return {
        "http": {
            "method": call.method,
            "url": url_hint(call.url),
            "status_code": result.status_code,
            "elapsed_ms": result.elapsed_ms,
        }
    }


def _outputs(result: HttpCallResult) -> dict[str, Any]:
    return {
        "status_code": result.status_code,
        "headers": dict(result.headers),
        "body": result.body,
        "json": dict(result.json) if result.json is not None else None,
    }


def _failure(result: HttpCallResult) -> tuple[RunErrorCode, str]:
    if result.status == "timeout":
        return RunErrorCode.HTTP_FAILED, result.error_message or _TIMEOUT_MESSAGE
    code = _ERRORS.get(result.error_code or "", RunErrorCode.HTTP_FAILED)
    return code, result.error_message or _FAILED_MESSAGE


class HttpRequestExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_config(node, HttpRequestConfig)
        try:
            call = http_call(config, ctx.resolve)
        except NodeExecutionError as exc:
            return failed(exc.code, exc.message)
        ctx.check_cancelled()
        result = await ctx.toolhub.http_request(call, ctx.tool_call(TOOL_NODE_CALL_ID))
        detail = _detail(call, result)
        if result.status != "succeeded":
            code, message = _failure(result)
            return failed(code, message, detail=detail)
        return NodeOutcome(status="succeeded", outputs=_outputs(result), detail=detail)
