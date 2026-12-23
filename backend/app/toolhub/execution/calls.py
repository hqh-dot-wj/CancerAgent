"""call_operation（docs/design/toolhub-v1.md 8.4、4.3–4.5，store-v1.md 第 9 节，归 B2）。

1. 取数：一条连接查询取齐绑定、工具和操作，不缓存；绑定要属于 ctx.agent_id，操作要可调用（2.7，
   判断同绑定接口，见 availability.py），否则按第 11 节报 REPUBLISH_REQUIRED 或 TOOL_UNAVAILABLE。
   这一步的失败不写 last_call_error、不记审计：操作没有被调用；
2. 参数：按复核过的 inputSchema 校验（execution/schemas.py 的 validate_arguments），技能的脚本再查
   skills/arguments.py 的几条。runtime 在请用户确认前用的是同一组函数，说明一字不差；
   确认：现在的定义要用户确认（availability.py 的 needs_confirmation，描述用的也是它）、
   ctx.confirmed 又为假的，到此为止，交回 CONFIRMATION_REQUIRED。runtime 是按早先取的描述决定要不要
   确认的，这中间定义可能变了，所以执行前由这里把关。操作没有被调用：不扣限流、不动熔断，不写
   last_call_error、不记审计，只记指标；
3. 截止时刻、熔断、限流（先扣绑定的桶，再扣工具的）、并发（4.3）；
   到这里按类型和来源分派：后台编写的函数工具交给 function_calls.py（executor-v1.md 10.5），从仓库
   装的函数包交给 package_calls.py，技能的脚本交给 skill_scripts.py。下面 4–7 是 MCP 的；
4. 凭据：解密服务地址和工具级或绑定级凭据（AAD 带行 id），组认证请求头，算凭据指纹；
5. 地址：服务地址的源要等于登记的 server_origin，再按 5.2 校验；
6. 调用：read_timeout 取工具的 timeout_ms 和 ctx.deadline 剩余时间中较小的（工具节点自己的
   timeout_ms 已由 runtime 折进 ctx.deadline）；外面再套一层多 2 秒的保护，B1 没按时返回也会结束；
7. 结果：再脱敏一遍（工具回显的凭据、地址里的密钥段），elapsed_ms 改成整次调用的耗时；
8–9. 熔断计数、last_call_error、排同步、审计、指标交给 call_effects.py。

不抛业务异常：失败都放在 ToolCallResult 里。取消（CancelledError）照样抛出去。
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Callable, Mapping
from typing import Any

from app.core.crypto import CryptoError, redact_text
from app.core.http_client import CircuitOpenError
from app.toolhub.admin.operation_views import input_schema_of
from app.toolhub.enums import (
    CallErrorCode,
    CredentialMode,
    ToolhubIssueCode,
    ToolSource,
    ToolType,
)
from app.toolhub.execution.availability import (
    CALL_ERRORS,
    CALL_MESSAGES,
    binding_issue,
    needs_confirmation,
    operation_issue,
)
from app.toolhub.execution.call_effects import (
    DEADLINE_PASSED,
    AcceptedCall,
    CallEffects,
    Stop,
    failure_result,
)
from app.toolhub.execution.egress import (
    REASON_URL,
    CheckedTarget,
    TargetNotAllowedError,
    origin_of,
)
from app.toolhub.execution.function_calls import FunctionCalls
from app.toolhub.execution.http_calls import TargetCheck
from app.toolhub.execution.limits import (
    BREAKER_RECOVERY_SECONDS,
    MCP_BREAKER_FAILURES,
    SCOPE_BINDING,
    SCOPE_TOOL,
    Bucket,
    CallLimits,
)
from app.toolhub.execution.package_calls import PackageFunctionCalls
from app.toolhub.execution.reading import ExecutionBase
from app.toolhub.execution.rows import BoundTool, CallTarget, belongs_to
from app.toolhub.execution.schemas import validate_arguments
from app.toolhub.execution.secrets import (
    SecretColumn,
    credential_fingerprint,
    decrypt_secret,
    mcp_auth_headers,
    mcp_secrets,
    redact_secrets,
    url_secrets,
)
from app.toolhub.execution.skill_scripts import SkillScriptCalls
from app.toolhub.mcp.contracts import McpCaller, McpCallOutcome, McpEndpoint, McpToolCall
from app.toolhub.service import ToolCallContext, ToolCallResult
from app.toolhub.skills.arguments import script_problem
from app.toolhub.tables import InstalledToolTable, ToolBindingTable

__all__ = ["GUARD_SECONDS", "CallRunner", "CallerSource"]

logger = logging.getLogger(__name__)

type CallerSource = Callable[[], McpCaller]

GUARD_SECONDS = 2.0
_MS_PER_SECOND = 1000
_UNKNOWN_TOOL = "unknown"

Code = CallErrorCode
Issue = ToolhubIssueCode

# 技能的脚本名是模型填的，不在清单里是填错了：交回模型改，不是要重新发布
_NOT_A_SCRIPT = frozenset({Issue.TOOL_OPERATION_NOT_FOUND, Issue.TOOL_OPERATION_REMOVED})
_CONFIRM_FIRST = (Code.CONFIRMATION_REQUIRED, "这个操作要先经用户确认，没有执行")


def _accepted(
    target: CallTarget | None, arguments: Mapping[str, Any], ctx: ToolCallContext, started: float
) -> AcceptedCall | ToolhubIssueCode:
    """第 1 步：可调用时组出 _Call，否则给出问题码（顺序同 check_bindings，不含使用权）。"""
    if target is None or not belongs_to(target.binding.agent_id, ctx.agent_id):
        return Issue.TOOL_BINDING_NOT_FOUND
    bound = BoundTool(target.binding, target.tool)
    issue = binding_issue(bound) or operation_issue(target.bound)
    if issue is not None:
        return issue
    definition = target.bound.definition if target.bound is not None else None
    if definition is None or definition.approved_definition is None:
        # 可调用的操作一定有复核过的定义（approved_pair 约束），这里只为收窄类型
        return Issue.TOOL_OPERATION_PENDING_REVIEW
    return AcceptedCall(target, definition, definition.approved_definition, arguments, ctx, started)


def _refusal(issue: ToolhubIssueCode, target: CallTarget | None) -> tuple[CallErrorCode, str]:
    """第 1 步没过时的错误码和说明。"""
    if target is not None and target.tool.type == ToolType.SKILL.value and issue in _NOT_A_SCRIPT:
        return Code.TOOL_ARGUMENTS_INVALID, "技能里没有这个脚本"
    return CALL_ERRORS.get(issue, Code.REPUBLISH_REQUIRED), CALL_MESSAGES.get(issue, "")


def _argument_problem(call: AcceptedCall) -> str | None:
    """参数不合法的说明；技能的脚本另有几条输入结构里写不了的。"""
    message = validate_arguments(input_schema_of(call.approved), call.arguments)
    if message is None and call.tool.type == ToolType.SKILL.value:
        return script_problem(call.arguments)
    return message


def _buckets(target: CallTarget) -> list[Bucket]:
    buckets: list[Bucket] = []
    per_binding = target.binding.rate_limit_per_minute
    if per_binding is not None and per_binding >= 1:
        buckets.append(Bucket(SCOPE_BINDING, target.binding.id, per_binding))
    if target.tool.rate_limit_per_minute >= 1:
        buckets.append(Bucket(SCOPE_TOOL, target.tool.id, target.tool.rate_limit_per_minute))
    return buckets


def _output_schema(approved: Mapping[str, Any]) -> Mapping[str, Any] | None:
    schema = approved.get("outputSchema")
    return schema if isinstance(schema, Mapping) else None


def _scrubbed(result: ToolCallResult, secrets: tuple[str, ...], elapsed_ms: int) -> ToolCallResult:
    """B1 已经脱敏过；这里按这次用到的密钥再遮一遍。data 嵌套太深遮不了时丢掉。"""
    try:
        data = redact_secrets(result.data, secrets) if result.data is not None else None
    except RecursionError:
        data = None
    message = result.error_message
    return dataclasses.replace(
        result,
        text=redact_text(result.text, secrets),
        data=data,
        error_message=redact_text(message, secrets) if message else message,
        elapsed_ms=elapsed_ms,
    )


class CallRunner:
    def __init__(
        self,
        base: ExecutionBase,
        *,
        limits: CallLimits,
        effects: CallEffects,
        target_check: TargetCheck,
        caller: CallerSource,
        functions: FunctionCalls,
        packages: PackageFunctionCalls,
        skills: SkillScriptCalls,
    ) -> None:
        self._settings = base.settings
        self._cipher = base.cipher
        self._reader = base.reader
        self._metrics = base.metrics
        self._clock = base.clock
        self._limits = limits
        self._effects = effects
        self._target_check = target_check
        self._caller = caller
        self._functions = functions
        self._packages = packages
        self._skills = skills

    def _elapsed(self, started: float) -> int:
        return max(0, int((self._clock() - started) * _MS_PER_SECOND))

    async def call(
        self, binding_id: str, operation: str, arguments: Mapping[str, Any], ctx: ToolCallContext
    ) -> ToolCallResult:
        started = self._clock()
        async with self._reader.read() as (_, repo):
            target = await repo.load_call_target(ctx.agent_id, binding_id, operation)
        accepted = _accepted(target, arguments, ctx, started)
        if isinstance(accepted, ToolhubIssueCode):
            return self._refused(_refusal(accepted, target), target, started)
        problem = _argument_problem(accepted)
        if problem is not None:
            return await self._effects.stopped(accepted, Stop(Code.TOOL_ARGUMENTS_INVALID, problem))
        if not ctx.confirmed and needs_confirmation(accepted.binding, accepted.definition):
            return self._refused(_CONFIRM_FIRST, target, started)
        return await self._attempt(accepted)

    def _refused(
        self, refusal: tuple[CallErrorCode, str], target: CallTarget | None, started: float
    ) -> ToolCallResult:
        """操作没有被调用：只记指标。"""
        code, message = refusal
        result = failure_result(code, message, self._elapsed(started), timeout=False)
        tool_id = target.tool.id if target is not None else _UNKNOWN_TOOL
        tool_type = target.tool.type if target is not None else ToolType.MCP.value
        seconds = result.elapsed_ms / _MS_PER_SECOND
        self._metrics.tool_call(tool_id, result.status, code.value, seconds, tool_type=tool_type)
        return result

    # ------------------------------------------------------------ 第 3 步

    def _precheck(self, call: AcceptedCall) -> Stop | None:
        if call.ctx.deadline <= self._clock():
            return DEADLINE_PASSED
        try:
            self._limits.breaker(call.tool.id).ensure_allowed()
        except CircuitOpenError:
            pause = int(BREAKER_RECOVERY_SECONDS)
            return Stop(Code.TOOL_FAILED, f"工具暂时不可用：连续失败后暂停调用 {pause} 秒")
        return None

    async def _throttle(self, call: AcceptedCall) -> Stop | None:
        buckets = _buckets(call.target)
        scope = await self._limits.take_tokens(buckets, deadline=call.ctx.deadline)
        if scope is None:
            return None
        self._metrics.rate_limited(scope)
        owner = "这个绑定" if scope == SCOPE_BINDING else "这个工具"
        return Stop(Code.TOOL_FAILED, f"{owner}的调用太频繁，已被限流")

    async def _attempt(self, call: AcceptedCall) -> ToolCallResult:
        stop = self._precheck(call) or await self._throttle(call)
        if stop is not None:
            return await self._effects.stopped(call, stop)
        tool = call.tool
        slot = await self._limits.acquire_slot(
            tool.id, tool.max_concurrency, deadline=call.ctx.deadline
        )
        if slot is None:
            full = Stop(Code.TOOL_FAILED, "工具的并发调用已满")
            return await self._effects.stopped(
                call, DEADLINE_PASSED if self._clock() >= call.ctx.deadline else full
            )
        try:
            return await self._dispatched(call)
        finally:
            slot.release()

    async def _dispatched(self, call: AcceptedCall) -> ToolCallResult:
        if call.tool.type == ToolType.SKILL.value:
            return await self._skills.call(call)
        if call.tool.type == ToolType.MCP.value:
            return await self._connected(call)
        if call.tool.source == ToolSource.STORE.value:
            return await self._packages.call(call)
        return await self._functions.call(call)

    # ------------------------------------------------------------ 第 4、5 步

    def _decrypted(
        self, tool: InstalledToolTable, binding: ToolBindingTable, url_token: str
    ) -> tuple[str, str | None]:
        """(服务地址, 凭据)；AAD 对不上时抛 CryptoError。"""
        url = decrypt_secret(self._cipher, SecretColumn.TOOL_URL, tool.id, url_token)
        if tool.credential_mode == CredentialMode.PER_BINDING.value:
            token, column, row_id = binding.secret_enc, SecretColumn.BINDING_CREDENTIAL, binding.id
        else:
            token, column, row_id = tool.secret_enc, SecretColumn.TOOL_CREDENTIAL, tool.id
        secret = decrypt_secret(self._cipher, column, row_id, token) if token is not None else None
        return url, secret

    async def _address(self, tool: InstalledToolTable, url: str) -> CheckedTarget | Stop:
        try:
            if origin_of(url) != tool.server_origin:
                raise TargetNotAllowedError("服务地址和登记的源不一致", reason=REASON_URL)
            return await self._target_check(url, self._settings)
        except TargetNotAllowedError as exc:
            reason, message = exc.reason, str(exc)
        except ValueError as exc:
            reason, message = REASON_URL, str(exc)
        self._metrics.egress_blocked(reason)
        return Stop(Code.HTTP_TARGET_NOT_ALLOWED, f"服务地址不允许访问：{message}")

    async def _endpoint(self, call: AcceptedCall) -> McpEndpoint | Stop:
        tool, binding = call.tool, call.binding
        if tool.server_url_enc is None:
            return Stop(Code.TOOL_UNAVAILABLE, "工具缺少服务地址，请管理员重新连接")
        try:
            url, secret = self._decrypted(tool, binding, tool.server_url_enc)
            names = tool.auth_header_names
            headers = mcp_auth_headers(tool.auth_kind, names, secret)
            secrets = (*mcp_secrets(tool.auth_kind, names, secret), *url_secrets(url))
        except CryptoError:
            logger.error("toolhub.call.secret_undecryptable", extra={"tool": tool.id})
            return Stop(Code.TOOL_UNAVAILABLE, "工具的服务地址或凭据无法解密，请管理员重新填写")
        except (ValueError, KeyError):
            return Stop(Code.TOOL_UNAVAILABLE, "工具的凭据格式不对，请管理员重新填写")
        checked = await self._address(tool, url)
        if isinstance(checked, Stop):
            return checked
        return McpEndpoint(
            tool_id=tool.id,
            tool_version=tool.version,
            server_url=url,
            auth_headers=headers,
            credential_fingerprint=credential_fingerprint(secret, binding.id),
            protocol_version=tool.protocol_version,
            server_discovery=tool.server_discovery,
            target=checked,
            secrets=tuple(dict.fromkeys(secrets)),
        )

    # ------------------------------------------------------------ 第 6–9 步

    async def _invoke(
        self, call: AcceptedCall, endpoint: McpEndpoint, seconds: float
    ) -> McpCallOutcome:
        request = McpToolCall(
            name=call.definition.name,
            arguments=call.arguments,
            idempotency_key=call.ctx.idempotency_key,
            read_timeout_seconds=seconds,
            output_schema=_output_schema(call.approved),
            side_effect=call.definition.side_effect,
        )
        try:
            async with asyncio.timeout(seconds + GUARD_SECONDS):
                return await self._caller().call_tool(endpoint, request)
        except TimeoutError:
            result = failure_result(Code.TOOL_TIMEOUT, "调用超时", 0, timeout=True)
            return McpCallOutcome(result=result, failure="timeout")

    async def _connected(self, call: AcceptedCall) -> ToolCallResult:
        endpoint = await self._endpoint(call)
        if isinstance(endpoint, Stop):
            return await self._effects.stopped(call, endpoint)
        remaining = call.ctx.deadline - self._clock()
        seconds = min(call.tool.timeout_ms / _MS_PER_SECOND, remaining)
        if seconds <= 0:
            return await self._effects.stopped(call, DEADLINE_PASSED)
        try:
            outcome = await self._invoke(call, endpoint, seconds)
        except asyncio.CancelledError:
            self._effects.interrupted(call)
            raise
        return await self._finished(call, outcome, endpoint.secrets)

    async def _finished(
        self, call: AcceptedCall, outcome: McpCallOutcome, secrets: tuple[str, ...]
    ) -> ToolCallResult:
        result = _scrubbed(outcome.result, secrets, self._elapsed(call.started))
        failed = outcome.failure is not None or result.status != "succeeded"
        note = (result.error_message or result.text or "调用失败") if failed else None
        record = call.record(
            status=result.status, error_code=result.error_code, elapsed_ms=result.elapsed_ms
        )
        record = dataclasses.replace(
            record,
            breaker=outcome.failure in MCP_BREAKER_FAILURES,
            error_note=note,
            resync=outcome.resync,
            secrets=secrets,
        )
        await self._effects.apply(record, call.ctx)
        return result
