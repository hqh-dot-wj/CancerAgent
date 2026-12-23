"""函数工具的调用（docs/design/executor-v1.md 10.4、10.5），归 P3。

call_operation 的前几步照旧（calls.py：取数、校验参数、截止时刻、熔断、限流、并发），到「调用」一步
按工具类型分派到这里：

1. 参数要能转成 JSON：模型给的参数里有 NaN、孤立的代理字符时报 TOOL_ARGUMENTS_INVALID，交回模型改；
2. 取当前版本：按 tool.current_version_id（和取数同一次查询读到的，操作的定义也是那次读的）查，
   每次都查，不缓存；查不到报 TOOL_UNAVAILABLE。缺必填配置的情况，前面的 binding_issue 已经挡住；
3. 配置：生效的值按凭据归属取（function_rules.config_owner_values：shared 在工具上，per_binding 在
   绑定上）；只传版本的 config_schema 里有的非密钥项，没填的项有 default 就用 default；
4. 密钥：解密工具或绑定的 secret_enc（AAD 是 TOOL_CREDENTIAL 加工具 id、BINDING_CREDENTIAL 加
   绑定 id），转回 {配置项名: 值}，只取 schema 里标了 x-secret 的项。解不开、格式不对同 MCP 的凭据：
   报 TOOL_UNAVAILABLE，写 last_call_error；
5. 调 executor（function_runs.FunctionRunner，第二道脱敏在它里面做）：超时取工具的 timeout_ms 和
   ctx.deadline 剩余时间中较小的那个，不到 1 ms 按运行的剩余时间用完处理；内存、域名、output_schema
   取版本的；request_id 是 ctx.idempotency_key，run_id 取 ctx 的；
6. 结果映射成 ToolCallResult（10.5 的表），elapsed_ms 是整次调用的耗时（同 MCP）：
   - 成功：data 是输出，text 是它的紧凑 JSON；text 超过 TOOLHUB_RESULT_MAX_TEXT_CHARS 截断，data
     序列化后超过 TOOLHUB_RESULT_MAX_DATA_BYTES 丢掉，都标 truncated（同 MCP）；
   - 输出不合 output_schema：TOOL_FAILED，说明写出第一处问题；
   - CODE_ERROR：TOOL_FAILED，「函数出错：<异常类型>：<消息>」，交给模型；
   - TIMEOUT：timeout、TOOL_TIMEOUT、「调用超时」，同 MCP 的超时；
   - SANDBOX_*、RUNNER_ERROR、EXECUTOR_ERROR、ISOLATION_UNAVAILABLE、连不上（SANDBOX_ERROR）：
     TOOL_FAILED，「执行服务暂时不可用」；写进 last_call_error 的说明另带 executor 的错误码；
   - 资源类、输出类和不认识的错误码：TOOL_FAILED，说明用 executor 给的（已脱敏）；
7. 熔断只计 SANDBOX_* 和超时（limits.EXECUTOR_BREAKER_FAILURES），用户代码抛的异常、输出不合格
   都记成功；
8. last_call_error、审计、指标交给 call_effects.py，另记 executor 的耗时和错误码。

有副作用的操作要确认，由 runtime 按操作的 side_effect 在调用前做，这里不管。取消照样抛出去。
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from app.core.crypto import CryptoError
from app.toolhub.enums import CallErrorCode, CredentialMode
from app.toolhub.execution.call_effects import (
    DEADLINE_PASSED,
    AcceptedCall,
    CallEffects,
    Stop,
    failure_result,
)
from app.toolhub.execution.function_runs import (
    FunctionCode,
    FunctionExecutor,
    FunctionInvocation,
    FunctionRunResult,
    encode_object,
)
from app.toolhub.execution.limits import EXECUTOR_BREAKER_FAILURES
from app.toolhub.execution.reading import ExecutionBase
from app.toolhub.execution.rows import FunctionVersionRow
from app.toolhub.execution.schemas import ARGUMENTS_INVALID_PREFIX, SchemaIssue
from app.toolhub.execution.secrets import SecretColumn, decrypt_secret, function_secret_values
from app.toolhub.executor.errors import ExecutorCode
from app.toolhub.function_rules import config_owner_values, is_secret_item, secret_config_names
from app.toolhub.service import ToolCallResult
from app.toolhub.tables import InstalledToolTable, ToolBindingTable

__all__ = ["FunctionCalls", "function_config"]

logger = logging.getLogger(__name__)

Code = CallErrorCode
Executor = ExecutorCode

_MS_PER_SECOND = 1000
_SEPARATOR = "："
_TIMEOUT_MESSAGE = "调用超时"
_UNAVAILABLE_MESSAGE = "执行服务暂时不可用"
_FAILED_MESSAGE = "函数执行失败"
_CODE_ERROR_PREFIX = "函数出错"
_OUTPUT_PREFIX = "函数的返回值不符合输出 schema"
# 10.5 的表里报「执行服务暂时不可用」的
_UNAVAILABLE_CODES = frozenset(
    code.value
    for code in (
        Executor.SANDBOX_BUSY,
        Executor.SANDBOX_ERROR,
        Executor.RUNNER_ERROR,
        Executor.EXECUTOR_ERROR,
        Executor.ISOLATION_UNAVAILABLE,
    )
)
# 资源类、输出类：executor 没给说明时用
_DEFAULT_MESSAGES: Mapping[str, str] = MappingProxyType(
    {
        Executor.MEMORY_LIMIT.value: "函数的内存用量超过上限",
        Executor.RESOURCE_LIMIT.value: "函数的资源用量超过上限",
        Executor.OUTPUT_TOO_LARGE.value: "函数的输出超过上限",
        Executor.OUTPUT_INVALID.value: "函数的返回值不合要求",
    }
)

_ARGUMENTS_NOT_JSON = Stop(
    Code.TOOL_ARGUMENTS_INVALID,
    f"{ARGUMENTS_INVALID_PREFIX}：有转不成 JSON 的值（NaN、Infinity 或孤立的代理字符）",
)
_NO_VERSION = Stop(Code.TOOL_UNAVAILABLE, "函数工具的当前版本不存在，请管理员重新发布")
_SECRETS_UNDECRYPTABLE = Stop(Code.TOOL_UNAVAILABLE, "函数工具的密钥配置无法解密，请管理员重新填写")
_SECRETS_MALFORMED = Stop(Code.TOOL_UNAVAILABLE, "函数工具的密钥配置格式不对，请管理员重新填写")


@dataclass(frozen=True, slots=True)
class _ResultLimits:
    text_chars: int
    data_bytes: int


def _properties(config_schema: Mapping[str, Any]) -> Mapping[str, Any]:
    properties = config_schema.get("properties")
    return properties if isinstance(properties, Mapping) else {}


def function_config(config_schema: Mapping[str, Any], values: Mapping[str, Any]) -> dict[str, Any]:
    """交给 ctx.config 的配置：只取 schema 里有的非密钥项，没填的项有 default 就用 default。"""
    config: dict[str, Any] = {}
    for name, item in _properties(config_schema).items():
        if is_secret_item(item):
            continue
        if name in values:
            config[name] = values[name]
        elif isinstance(item, Mapping) and "default" in item:
            config[name] = item["default"]
    return config


def _secret_owner(
    tool: InstalledToolTable, binding: ToolBindingTable
) -> tuple[str | None, SecretColumn, str]:
    """密钥配置的密文和 AAD：shared 在工具上，per_binding 在绑定上（同 MCP 的凭据）。"""
    if tool.credential_mode == CredentialMode.PER_BINDING.value:
        return binding.secret_enc, SecretColumn.BINDING_CREDENTIAL, binding.id
    return tool.secret_enc, SecretColumn.TOOL_CREDENTIAL, tool.id


# ---------------------------------------------------------------- 结果


def _succeeded(output: Mapping[str, Any], limits: _ResultLimits, elapsed_ms: int) -> ToolCallResult:
    """data 是输出，text 是它的紧凑 JSON；超限的处理同 MCP（mcp/results.py）。"""
    data: dict[str, Any] | None = dict(output)
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    truncated = False
    if len(text.encode("utf-8", "surrogatepass")) > limits.data_bytes:
        data, truncated = None, True
    if len(text) > limits.text_chars:
        text, truncated = text[: limits.text_chars], True
    return ToolCallResult(
        status="succeeded",
        text=text,
        data=data,
        error_code=None,
        error_message=None,
        elapsed_ms=elapsed_ms,
        truncated=truncated,
    )


def _code_error(run: FunctionRunResult) -> str:
    """「函数出错：<异常类型>：<消息>」；缺哪段就省掉哪段。"""
    parts = [part for part in (run.error_type, run.error_message) if part]
    return _SEPARATOR.join([_CODE_ERROR_PREFIX, *parts])


def _failure_message(run: FunctionRunResult) -> str:
    code = run.error_code or ""
    if code == Executor.CODE_ERROR:
        return _code_error(run)
    if code in _UNAVAILABLE_CODES:
        return _UNAVAILABLE_MESSAGE
    return run.error_message or _DEFAULT_MESSAGES.get(code, _FAILED_MESSAGE)


def _call_result(run: FunctionRunResult, limits: _ResultLimits, elapsed_ms: int) -> ToolCallResult:
    """10.5 的表。"""
    if run.status == "succeeded" and run.output is not None:
        if run.output_issues:
            first = run.output_issues[0]
            message = f"{_OUTPUT_PREFIX}{_SEPARATOR}{SchemaIssue(first.path, first.message)}"
            return failure_result(Code.TOOL_FAILED, message, elapsed_ms, timeout=False)
        return _succeeded(run.output, limits, elapsed_ms)
    if run.status == "timeout":
        return failure_result(Code.TOOL_TIMEOUT, _TIMEOUT_MESSAGE, elapsed_ms, timeout=True)
    return failure_result(Code.TOOL_FAILED, _failure_message(run), elapsed_ms, timeout=False)


def _note(run: FunctionRunResult, result: ToolCallResult) -> str | None:
    """写进 last_call_error 的说明；报「执行服务暂时不可用」的另带 executor 的错误码。"""
    if result.status == "succeeded":
        return None
    message = result.error_message or _FAILED_MESSAGE
    if run.error_code in _UNAVAILABLE_CODES:
        return f"{message}（{run.error_code}）"
    return message


# ---------------------------------------------------------------- 调用


class FunctionCalls:
    """CallRunner 分派来的函数工具调用：取版本、配置和密钥，调 executor，映射结果，记附带动作。"""

    def __init__(
        self, base: ExecutionBase, *, effects: CallEffects, executor: FunctionExecutor
    ) -> None:
        self._base = base
        self._effects = effects
        self._executor = executor
        settings = base.settings
        self._limits = _ResultLimits(
            settings.toolhub_result_max_text_chars, settings.toolhub_result_max_data_bytes
        )

    async def call(self, call: AcceptedCall) -> ToolCallResult:
        prepared = await self._prepared(call)
        if isinstance(prepared, Stop):
            return await self._effects.stopped(call, prepared)
        code, invocation = prepared
        try:
            run = await self._executor.run(code, invocation)
        except asyncio.CancelledError:
            self._effects.interrupted(call)
            raise
        return await self._finished(call, run, tuple(invocation.secrets.values()))

    async def _prepared(self, call: AcceptedCall) -> tuple[FunctionCode, FunctionInvocation] | Stop:
        if encode_object(call.arguments) is None:
            return _ARGUMENTS_NOT_JSON
        version = await self._version(call.tool)
        if version is None:
            return _NO_VERSION
        secrets = self._secrets(call, version.config_schema)
        if isinstance(secrets, Stop):
            return secrets
        timeout_ms = self._timeout_ms(call)
        if timeout_ms < 1:
            return DEADLINE_PASSED
        values, _ = config_owner_values(call.tool, call.binding)
        code = FunctionCode(
            source=version.source,
            memory_mb=version.memory_mb,
            allowed_domains=version.allowed_domains,
            output_schema=version.output_schema,
        )
        invocation = FunctionInvocation(
            arguments=call.arguments,
            timeout_ms=timeout_ms,
            request_id=call.ctx.idempotency_key,
            config=function_config(version.config_schema, values),
            secrets=secrets,
            run_id=call.ctx.run_id,
        )
        return code, invocation

    async def _version(self, tool: InstalledToolTable) -> FunctionVersionRow | None:
        """当前版本，每次都查；版本 id 用取数时读到的，和操作的定义是同一时刻的。"""
        version_id = tool.current_version_id
        if version_id is None:
            return None
        async with self._base.reader.read() as (_, repo):
            return await repo.load_function_version(tool.id, version_id)

    def _secrets(
        self, call: AcceptedCall, config_schema: Mapping[str, Any]
    ) -> dict[str, str] | Stop:
        """{配置项名: 值}，只取 schema 里标了 x-secret 的项；schema 里没有密钥项时不解密。"""
        names = secret_config_names(config_schema)
        token, column, row_id = _secret_owner(call.tool, call.binding)
        if not names or token is None:
            return {}
        try:
            plaintext = decrypt_secret(self._base.cipher, column, row_id, token)
            values = function_secret_values(plaintext)
        except CryptoError:
            logger.error("toolhub.call.secret_undecryptable", extra={"tool": call.tool.id})
            return _SECRETS_UNDECRYPTABLE
        except ValueError:
            return _SECRETS_MALFORMED
        return {name: values[name] for name in names if name in values}

    def _timeout_ms(self, call: AcceptedCall) -> int:
        left_ms = int((call.ctx.deadline - self._base.clock()) * _MS_PER_SECOND)
        return min(call.tool.timeout_ms, left_ms)

    async def _finished(
        self, call: AcceptedCall, run: FunctionRunResult, secrets: tuple[str, ...]
    ) -> ToolCallResult:
        elapsed = self._effects.elapsed_ms(call.started)
        result = _call_result(run, self._limits, elapsed)
        record = call.record(status=result.status, error_code=result.error_code, elapsed_ms=elapsed)
        record = dataclasses.replace(
            record,
            breaker=run.error_code in EXECUTOR_BREAKER_FAILURES,
            error_note=_note(run, result),
            secrets=secrets,
        )
        seconds = run.elapsed_ms / _MS_PER_SECOND
        self._base.metrics.executor_call(call.tool.id, run.status, run.error_code, seconds)
        await self._effects.apply(record, call.ctx)
        return result
