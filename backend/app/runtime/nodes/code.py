"""代码节点的执行器（docs/design/executor-v1.md 9.3、9.4、8.4）。

- 输入按名字取值（常量或引用，被跳过的节点的输出是 None），组成 CodeCall 交给
  ctx.toolhub.run_code，call_id 固定为 "node"；超时由 toolhub 取节点的 timeout_ms 和整次运行
  剩余时间的较小值。不连 executor，不重试：可重试的 SANDBOX_UNAVAILABLE 由错误策略决定重来；
- 成功时按声明取输出：声明的键都要在，值的类型要和声明一致（同变量池的规则：null 算一致，number
  不含 bool，数组逐项查），多出来的键丢掉；不符的报 CODE_OUTPUT_INVALID，说明里写第一个不符的
  键和应有的类型。file、array[file] 一律不收：校验已经拦下，这里防伪造的文件对象；
- 失败按 8.4 把 executor 的错误码换成运行错误码，说明用 executor 给的（最多 2000 个字符）；
- detail.code 记 stdout、stderr（在 executor 给的 64 KiB 上再截到前 8 KiB）、是否截断、traceback
  （最多 8 KiB）、elapsed_ms。成功、失败都记；
- 不发 tool.call、tool.result，不会暂停。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

from app.agent.dsl import CodeConfig, CodeOutput
from app.agent.dsl.nodes import CODE_OUTPUT_FILE_TYPES
from app.runtime.engine.context import (
    TOOL_NODE_CALL_ID,
    NodeContext,
    NodeOutcome,
    NonPausingExecutor,
    PlannedNode,
    failed,
)
from app.runtime.engine.pool import value_matches
from app.runtime.engine.publisher import cut_utf8
from app.runtime.enums import RunErrorCode
from app.runtime.harness.calls import node_config
from app.runtime.json_values import storable
from app.toolhub.service import CodeCall, CodeCallResult, StreamText

__all__ = ["DETAIL_TEXT_MAX_BYTES", "ERROR_MESSAGE_MAX_CHARS", "CodeExecutor"]

DETAIL_TEXT_MAX_BYTES = 8 * 1024
ERROR_MESSAGE_MAX_CHARS = 2000

# 8.4：executor 的错误码（5.7）→ 运行错误码；表里没有的（RUNNER_ERROR、ISOLATION_UNAVAILABLE、
# 平台判定的 EXECUTOR_ERROR 等）都是 INTERNAL_ERROR
_ERRORS: Mapping[str, RunErrorCode] = MappingProxyType(
    {
        "CODE_ERROR": RunErrorCode.CODE_FAILED,
        "TIMEOUT": RunErrorCode.CODE_TIMEOUT,
        "MEMORY_LIMIT": RunErrorCode.CODE_RESOURCE_LIMIT,
        "RESOURCE_LIMIT": RunErrorCode.CODE_RESOURCE_LIMIT,
        "OUTPUT_TOO_LARGE": RunErrorCode.CODE_RESOURCE_LIMIT,
        "OUTPUT_INVALID": RunErrorCode.CODE_OUTPUT_INVALID,
        "SANDBOX_BUSY": RunErrorCode.SANDBOX_UNAVAILABLE,
        "SANDBOX_ERROR": RunErrorCode.SANDBOX_UNAVAILABLE,
    }
)
_MESSAGES: Mapping[RunErrorCode, str] = MappingProxyType(
    {
        RunErrorCode.CODE_FAILED: "代码运行出错",
        RunErrorCode.CODE_TIMEOUT: "代码运行超时",
        RunErrorCode.CODE_RESOURCE_LIMIT: "代码超出了资源限制",
        RunErrorCode.CODE_OUTPUT_INVALID: "代码的返回值和声明的输出不一致",
        RunErrorCode.SANDBOX_UNAVAILABLE: "代码沙箱暂时不可用",
        RunErrorCode.INTERNAL_ERROR: "代码执行服务出错",
    }
)


def _text(stream: StreamText) -> tuple[str, bool]:
    whole = storable(stream.text)  # 换过字符的不算截断
    text = cut_utf8(whole, DETAIL_TEXT_MAX_BYTES)
    return text, stream.truncated or text != whole


def _detail(result: CodeCallResult) -> dict[str, Any]:
    stdout, stdout_truncated = _text(result.stdout)
    stderr, stderr_truncated = _text(result.stderr)
    traceback = result.traceback
    return {
        "code": {
            "stdout": stdout,
            "stderr": stderr,
            "stdout_truncated": stdout_truncated,
            "stderr_truncated": stderr_truncated,
            "traceback": cut_utf8(traceback, DETAIL_TEXT_MAX_BYTES) if traceback else None,
            "elapsed_ms": result.elapsed_ms,
        }
    }


def _failure(result: CodeCallResult) -> tuple[RunErrorCode, str]:
    if result.status == "timeout":
        code = RunErrorCode.CODE_TIMEOUT
    else:
        code = _ERRORS.get(result.error_code or "", RunErrorCode.INTERNAL_ERROR)
    message = (result.error_message or "").strip()[:ERROR_MESSAGE_MAX_CHARS]
    return code, message or _MESSAGES[code]


def _output_problem(output: Mapping[str, Any], declared: Sequence[CodeOutput]) -> str | None:
    """第一个不符合声明的输出；都符合时为 None。"""
    for item in declared:
        expected = item.type.value
        if item.name not in output:
            return f"返回值里没有 {item.name}（应为 {expected}）"
        if item.type in CODE_OUTPUT_FILE_TYPES or not value_matches(output[item.name], item.type):
            return f"返回值里的 {item.name} 应为 {expected}"
    return None


class CodeExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_config(node, CodeConfig)
        arguments = {
            item.name: None if item.value is None else ctx.resolve(item.value)
            for item in config.inputs
        }
        call = CodeCall(source=config.code, arguments=arguments, timeout_ms=config.timeout_ms)
        ctx.check_cancelled()
        result = await ctx.toolhub.run_code(call, ctx.tool_call(TOOL_NODE_CALL_ID))
        detail = _detail(result)
        if result.status != "succeeded":
            code, message = _failure(result)
            return failed(code, message, detail=detail)
        output = result.output or {}
        # 同 code_outputs（即 node.outputs）：名字还空着的不算
        declared = [item for item in config.outputs if item.name]
        problem = _output_problem(output, declared)
        if problem is not None:
            return failed(RunErrorCode.CODE_OUTPUT_INVALID, problem, detail=detail)
        outputs = {item.name: output[item.name] for item in declared}
        return NodeOutcome(status="succeeded", outputs=outputs, detail=detail)
