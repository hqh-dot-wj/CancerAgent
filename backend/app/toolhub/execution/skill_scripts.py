"""技能脚本的调用（docs/design/store-v1.md 8.4、10.1、10.2）。

call_operation 的前几步照旧（calls.py：取数、校验参数、截止时刻、熔断、限流、并发），到「调用」一步
分派到 SkillScriptCalls：

1. 取当前版本的清单、权限摘要和制品，配置和密钥，做法同从仓库装的函数包（package_calls.py）；
2. 独占技能会话（skills/sessions.py），读最新的一份工作区快照，把 files 参数写进去；
3. 调 executor（kind = SCRIPT）。超时取清单的、工具的、运行的剩余时间里最小的；
4. 脚本自己退出就是 succeeded，退出码不是 0 也一样。executor 交回来的快照整份查过才存；它说没有变化
   时，files 写了东西的也要存；
5. 结果的文本、详情在 skills/results.py：输出先脱敏再截断。

没成的：
- executor 判定的失败（超时、资源超限、沙箱不可用等）映射同函数工具（executor_failures.py），说明里
  写着脚本跑没跑过。工作区还是执行前的样子，已有的输出照样交回去。工作区超限、有存不下的文件名，
  是跑完以后收工作区时才查出来的，文本里写明已经跑完；
- 脚本跑完了、工作区没存下来（快照不合规、对象存储或库出错、同时被别的执行改了）：TOOL_FAILED，说明
  里写已经跑过和退出码，免得当成没跑、再跑一遍。

从发出请求到存好工作区，中间被取消的按「调用中被取消」记审计。
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from app.core.crypto import CryptoError
from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_STATUS_SUCCEEDED,
    ExecuteRequest,
)
from app.toolhub.enums import CallErrorCode
from app.toolhub.execution.call_effects import (
    DEADLINE_PASSED,
    AcceptedCall,
    CallEffects,
    Stop,
    failure_result,
)
from app.toolhub.execution.config_secrets import config_secrets
from app.toolhub.execution.executor_failures import (
    FailureWording,
    failed_run_result,
    failure_note,
)
from app.toolhub.execution.function_calls import function_config
from app.toolhub.execution.limits import EXECUTOR_BREAKER_FAILURES
from app.toolhub.execution.package_reading import missing_version
from app.toolhub.execution.script_requests import ScriptCode, ScriptInvocation, script_request
from app.toolhub.execution.skill_base import SkillBase, stop_of
from app.toolhub.executor.client import (
    PACKAGE_GRACE_SECONDS,
    READ_GRACE_SECONDS,
    ExecutorCaller,
)
from app.toolhub.executor.errors import ExecutorCode, ExecutorFailure
from app.toolhub.executor.redact import Redactor
from app.toolhub.function_rules import config_owner_values
from app.toolhub.packages.manifests import config_schema_of
from app.toolhub.service import ToolCallContext, ToolCallResult
from app.toolhub.skill_tables import SkillWorkspaceTable
from app.toolhub.skills.arguments import ScriptInput, script_input
from app.toolhub.skills.describing import script_paths
from app.toolhub.skills.errors import SkillArgumentsError, SkillError, WorkspaceTooLargeError
from app.toolhub.skills.paths import in_tmp
from app.toolhub.skills.results import ScriptReport, clip_text, script_report
from app.toolhub.skills.snapshot import Snapshot, count_files, pack, unpack

__all__ = ["SkillScriptCalls"]

logger = logging.getLogger(__name__)

Code = CallErrorCode
Executor = ExecutorCode

_MS_PER_SECOND = 1000
# 一次请求在脚本的超时以外还要多久：读超时多等的，加上建连和写请求体
_REQUEST_SECONDS = READ_GRACE_SECONDS + PACKAGE_GRACE_SECONDS + 30.0
_UNCHANGED = "工作区还是执行前的样子"
# 脚本自己跑完了、收工作区时才会报的
_AFTER_RUNNING = frozenset({Executor.WORKSPACE_TOO_LARGE.value, Executor.OUTPUT_INVALID.value})
_WORDING = FailureWording(
    subject="脚本",
    fallback="脚本执行失败",
    by_code=MappingProxyType(
        {
            Executor.MEMORY_LIMIT.value: "脚本的内存用量超过上限",
            Executor.RESOURCE_LIMIT.value: "脚本的资源用量超过上限",
            Executor.OUTPUT_TOO_LARGE.value: "脚本的输出超过上限",
            Executor.WORKSPACE_TOO_LARGE.value: "工作区超出上限",
        }
    ),
)
_SECRETS_UNDECRYPTABLE = Stop(Code.TOOL_UNAVAILABLE, "技能的密钥配置无法解密，请管理员重新填写")
_SECRETS_MALFORMED = Stop(Code.TOOL_UNAVAILABLE, "技能的密钥配置格式不对，请管理员重新填写")


@dataclass(frozen=True, slots=True)
class _Script:
    """取到的脚本。timeout_ms 是单次的上限，还没和运行的剩余时间比。"""

    code: ScriptCode
    given: ScriptInput
    timeout_ms: int
    config: Mapping[str, Any]
    secrets: Mapping[str, str] = field(repr=False)
    redactor: Redactor = field(repr=False)


@dataclass(frozen=True, slots=True)
class _Before:
    """执行前的工作区。"""

    stored: SkillWorkspaceTable | None  # 库里最新的一份；还没有写过时为空
    sent: bytes = field(repr=False)  # 随请求带去的快照
    written: Snapshot | None = None  # 写进了 files 的：脚本什么都没改时也要存下来


@dataclass(frozen=True, slots=True)
class _Outcome:
    """发给 executor 以后的结果。"""

    seconds: float
    code: str | None = None  # executor 的错误码；脚本跑完了为空
    detail: str | None = None  # executor 给的说明，已脱敏
    report: ScriptReport | None = None  # 没拿到响应时为空
    lost: str | None = None  # 脚本跑完了，工作区没存下来的原因

    @property
    def status(self) -> str:
        if self.code is None:
            return "succeeded"
        return "timeout" if self.code == Executor.TIMEOUT else "failed"


def _with_files(data: bytes, files: Mapping[str, bytes]) -> tuple[bytes, Snapshot | None]:
    """把 files 写进快照：（带去执行的，要留下的）。临时目录里的只给这一次的脚本用，不留下。"""
    workspace = unpack(data)
    for path, content in files.items():
        workspace.write(path, content)
    temporary = [path for path in files if in_tmp(path)]
    if not temporary:
        written = workspace.snapshot()
        return written.data, written
    lasting = len(temporary) < len(files)
    return pack(workspace), workspace.without_tmp().snapshot() if lasting else None


def _failed_text(report: ScriptReport, code: str) -> str:
    """执行失败时交回去的文本：已有的输出，和工作区现在的样子。"""
    note = f"脚本已经跑完，{_UNCHANGED}" if code in _AFTER_RUNNING else _UNCHANGED
    return f"{report.text}\n{note}" if report.text else note


def _call_result(outcome: _Outcome, elapsed_ms: int) -> ToolCallResult:
    """状态、错误码和说明；文本和详情由调用方补上。"""
    if outcome.code is not None:
        return failed_run_result(outcome.code, outcome.detail, _WORDING, elapsed_ms)
    if outcome.lost is not None:
        exit_code = outcome.report.exit_code if outcome.report is not None else None
        message = f"脚本已经运行（退出码 {exit_code}），但工作区没有存下来：{outcome.lost}"
        return failure_result(Code.TOOL_FAILED, message, elapsed_ms, timeout=False)
    return ToolCallResult(
        status="succeeded",
        text="",
        data=None,
        error_code=None,
        error_message=None,
        elapsed_ms=elapsed_ms,
        truncated=False,
    )


class SkillScriptCalls:
    """CallRunner 分派来的技能脚本。"""

    def __init__(self, skill: SkillBase, *, effects: CallEffects, executor: ExecutorCaller) -> None:
        self._skill = skill
        self._base = skill.execution
        self._sessions = skill.sessions
        self._effects = effects
        self._executor = executor

    async def call(self, call: AcceptedCall) -> ToolCallResult:
        try:
            outcome = await self._attempt(call)
        except SkillError as exc:
            outcome = stop_of(exc)
        if isinstance(outcome, Stop):
            return await self._effects.stopped(call, outcome)
        return await self._finished(call, outcome)

    async def _attempt(self, call: AcceptedCall) -> _Outcome | Stop:
        given = script_input(call.arguments)
        self._sessions.require_ready()
        script = await self._prepared(call, given)
        if isinstance(script, Stop):
            return script
        running = script.timeout_ms / _MS_PER_SECOND + _REQUEST_SECONDS
        async with self._sessions.exclusive(call.ctx, running_seconds=running):
            return await self._run(call, script)

    # ------------------------------------------------------------ 取脚本、配置和密钥

    async def _prepared(self, call: AcceptedCall, given: ScriptInput) -> _Script | Stop:
        tool, packages = call.tool, self._skill.packages
        version = await packages.version(tool)
        path = None if version is None else script_paths(version.manifest).get(call.definition.name)
        if version is None or path is None:
            return missing_version(tool)
        archive = await packages.archive(
            version.object_key, version.sha256, deadline=call.ctx.deadline
        )
        if isinstance(archive, Stop):
            return archive
        schema = config_schema_of(version.manifest)
        secrets = self._secrets(call, schema)
        if isinstance(secrets, Stop):
            return secrets
        limits = version.permissions["limits"]
        values, _ = config_owner_values(tool, call.binding)
        code = ScriptCode(
            archive=archive,
            sha256=version.sha256,
            path=path,
            runtime=version.manifest["runtime"]["base"],
            memory_mb=limits["memoryMb"],
            allowed_domains=tuple(version.permissions["network"]),
        )
        return _Script(
            code=code,
            given=given,
            timeout_ms=min(tool.timeout_ms, limits["timeoutSeconds"] * _MS_PER_SECOND),
            config=function_config(schema, values),
            secrets=secrets,
            redactor=await self._skill.redactor(call.ctx.agent_id, secrets.values()),
        )

    def _secrets(self, call: AcceptedCall, schema: Mapping[str, Any]) -> dict[str, str] | Stop:
        try:
            return config_secrets(self._base.cipher, call.tool, call.binding, schema)
        except CryptoError:
            logger.error("toolhub.call.secret_undecryptable", extra={"tool": call.tool.id})
            return _SECRETS_UNDECRYPTABLE
        except ValueError:
            return _SECRETS_MALFORMED

    # ------------------------------------------------------------ 独占会话以后

    async def _run(self, call: AcceptedCall, script: _Script) -> _Outcome | Stop:
        async with self._sessions.within_deadline(call.ctx):
            before = await self._before(call.ctx, script.given.files)
        left_ms = int((call.ctx.deadline - self._base.clock()) * _MS_PER_SECOND)
        timeout_ms = min(script.timeout_ms, left_ms)
        if timeout_ms < 1:
            return DEADLINE_PASSED
        invocation = ScriptInvocation(
            args=script.given.args,
            timeout_ms=timeout_ms,
            request_id=call.ctx.idempotency_key,
            run_id=call.ctx.run_id,
            config=script.config,
            secrets=script.secrets,
            workspace=before.sent,
        )
        request = script_request(script.code, invocation)
        if isinstance(request, ExecutorFailure):
            return _Outcome(0.0, code=request.code.value, detail=request.message)
        try:
            return await self._executed(call.ctx, request, before, script.redactor)
        except asyncio.CancelledError:
            self._effects.interrupted(call)
            raise

    async def _before(self, ctx: ToolCallContext, files: Mapping[str, bytes]) -> _Before:
        stored = await self._sessions.latest(ctx)
        data = await self._sessions.read(stored)
        if not files:
            return _Before(stored, data)
        try:
            sent, written = await asyncio.to_thread(_with_files, data, files)
        except WorkspaceTooLargeError as exc:
            raise SkillArgumentsError(f"写进 files 以后{exc}") from exc
        return _Before(stored, sent, written)

    async def _executed(
        self, ctx: ToolCallContext, request: ExecuteRequest, before: _Before, redactor: Redactor
    ) -> _Outcome:
        started = self._base.clock()
        reply = await self._executor.execute(request)
        seconds = max(0.0, self._base.clock() - started)
        if isinstance(reply, ExecutorFailure):
            return _Outcome(seconds, code=reply.code.value, detail=reply.message)
        seconds = reply.duration_ms / _MS_PER_SECOND or seconds
        report = await asyncio.to_thread(script_report, reply, redactor)
        if reply.status != EXECUTION_STATUS_SUCCEEDED:
            code = reply.error_code or Executor.RUNNER_ERROR.value
            return _Outcome(seconds, code, redactor.text(reply.error_message), report)
        try:
            await self._keep(ctx, before, reply.workspace)
        except SkillError as exc:
            extra = {"run_id": ctx.run_id, "cause": str(exc)}
            logger.error("toolhub.skill.workspace_lost", extra=extra)
            report = dataclasses.replace(report, changes=())
            return _Outcome(seconds, report=report, lost=str(exc))
        return _Outcome(seconds, report=report)

    async def _keep(self, ctx: ToolCallContext, before: _Before, data: bytes) -> None:
        """存下执行后的工作区；data 为空表示脚本没有改动。"""
        after = before.written
        if data:
            after = Snapshot(data, await asyncio.to_thread(count_files, data))
        if after is not None:
            await self._sessions.save(ctx, before.stored, after)
        elif before.stored is not None:
            await self._sessions.extend(before.stored)

    # ------------------------------------------------------------ 结果

    async def _finished(self, call: AcceptedCall, outcome: _Outcome) -> ToolCallResult:
        elapsed = self._effects.elapsed_ms(call.started)
        result = self._with_report(_call_result(outcome, elapsed), outcome)
        record = call.record(status=result.status, error_code=result.error_code, elapsed_ms=elapsed)
        message = result.error_message
        record = dataclasses.replace(
            record,
            breaker=outcome.code in EXECUTOR_BREAKER_FAILURES,
            error_note=None if message is None else failure_note(outcome.code, message),
        )
        self._base.metrics.executor_call(
            call.tool.id, outcome.status, outcome.code, outcome.seconds
        )
        await self._effects.apply(record, call.ctx)
        return result

    def _with_report(self, result: ToolCallResult, outcome: _Outcome) -> ToolCallResult:
        """脚本的输出不管成没成都交回去：超时、内存超限的，看输出才知道跑到了哪里。"""
        report = outcome.report
        if report is None:
            return result
        text = report.text if outcome.code is None else _failed_text(report, outcome.code)
        text, cut = clip_text(text, self._base.settings.toolhub_result_max_text_chars)
        return dataclasses.replace(result, text=text, data=report.data(), truncated=cut)
