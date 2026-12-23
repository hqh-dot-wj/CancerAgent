"""call_operation 收尾的附带动作（docs/design/toolhub-v1.md 4.3、4.5、第 10 节，归 B2）。

MCP 工具（calls.py）和函数工具（function_calls.py）共用：确认可调用以后的一次调用是 AcceptedCall，
没调到服务就结束的是 Stop（stopped 组失败结果并记附带动作），调用中被取消的走 interrupted。

- 熔断：只有到了服务那一步的结果才算；哪些算失败按工具类型分（limits.py 的 MCP_BREAKER_FAILURES、
  EXECUTOR_BREAKER_FAILURES），算失败的记一次失败，其余记成功（连续计数清零）；
- last_call_error：操作确认可调用以后的失败都写（参数不合法、限流、并发已满、熔断、地址被拦、
  凭据解不开、服务返回的各种失败、超时）。同一工具 1 分钟最多写一次：Redis 的 SET NX EX 去重，
  没有 Redis 或 Redis 出错时按进程去重。写库前先脱敏，截到 512 个字符；
- 排同步：结果要求排同步（未知工具、-32602、连续两次 HeaderMismatch）时，把工具的 next_sync_at
  提前到现在，由 B1 的同步任务去取列表。同一工具至少隔 TOOLHUB_RESYNC_COOLDOWN_SECONDS：
  Redis 键去重，库里再按 last_synced_at 挡一次；
- 审计：有副作用的操作每次调用都记 toolhub.operation.call（成功、失败，调用中被取消的也记），
  用 record_detached，summary 不放参数值和凭据，只放参数的键名；
- 指标：ap_tool_executions_total（tool_type 取工具的类型）、ap_toolhub_call_duration_seconds、
  ap_toolhub_call_errors_total。

写库、写审计出错只记日志，不影响已经得到的调用结果。
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from app.core.audit import ActorType, AuditActor, AuditEvent, AuditOutcome, AuditSink
from app.core.crypto import redact_text
from app.iam.permissions import ResourceType
from app.toolhub.enums import CallErrorCode, ToolType
from app.toolhub.execution.limits import CallLimits, ClaimStore
from app.toolhub.execution.metrics import ExecutionMetrics
from app.toolhub.execution.reading import Reader
from app.toolhub.execution.rows import CallTarget
from app.toolhub.service import ToolCallContext, ToolCallResult
from app.toolhub.tables import (
    ERROR_MAX_LENGTH,
    InstalledToolTable,
    ToolBindingTable,
    ToolOperationTable,
)

__all__ = [
    "ARGUMENT_KEYS_MAX",
    "AUDIT_ACTION",
    "CALL_ERROR_DEDUPE_SECONDS",
    "CANCELLED",
    "CANCELLED_CODE",
    "DEADLINE_PASSED",
    "AcceptedCall",
    "CallEffects",
    "CallRecord",
    "Stop",
    "argument_keys",
    "failure_result",
]

logger = logging.getLogger(__name__)

AUDIT_ACTION = "toolhub.operation.call"
AUDIT_CATEGORY = "toolhub"
CALL_ERROR_DEDUPE_SECONDS = 60
IDEMPOTENCY_PREFIX_LENGTH = 8
ARGUMENT_KEYS_MAX = 50
ARGUMENT_KEY_MAX_CHARS = 64
# 进程内去重表超过这么多项时清掉过期的
_LOCAL_CLAIMS_PRUNE = 1024
_ELLIPSIS = "…"
_MS_PER_SECOND = 1000
CANCELLED = "cancelled"
CANCELLED_CODE = "CANCELLED"


@dataclass(frozen=True, slots=True)
class CallRecord:
    """一次调用要记的东西。breaker 为 None 表示没到服务那一步，不动熔断。"""

    tool_id: str
    tool_name: str
    binding_id: str
    operation: str
    side_effect: bool
    status: str  # succeeded、failed、timeout、cancelled
    error_code: str | None
    elapsed_ms: int
    breaker: bool | None = None  # True：记一次失败；False：记成功
    error_note: str | None = None  # 要写进 last_call_error 的说明
    resync: bool = False
    secrets: tuple[str, ...] = ()
    argument_keys: tuple[str, ...] = ()
    tool_type: str = ToolType.MCP.value  # ap_tool_executions_total 的 tool_type


def argument_keys(arguments: object) -> tuple[str, ...]:
    """审计里的参数键名：排序、去重，最多 50 个，每个最长 64 个字符。"""
    if not isinstance(arguments, Mapping):
        return ()
    keys = sorted({str(key)[:ARGUMENT_KEY_MAX_CHARS] for key in arguments})
    return tuple(keys[:ARGUMENT_KEYS_MAX])


@dataclass(frozen=True, slots=True)
class AcceptedCall:
    """确认可调用以后的一次调用（calls.py 第 1 步组出），MCP 和函数工具共用。"""

    target: CallTarget
    definition: ToolOperationTable
    approved: Mapping[str, Any]
    arguments: Mapping[str, Any]
    ctx: ToolCallContext
    started: float

    @property
    def tool(self) -> InstalledToolTable:
        return self.target.tool

    @property
    def binding(self) -> ToolBindingTable:
        return self.target.binding

    def record(self, *, status: str, error_code: str | None, elapsed_ms: int) -> CallRecord:
        return CallRecord(
            tool_id=self.tool.id,
            tool_name=self.tool.name,
            binding_id=self.binding.id,
            operation=self.definition.name,
            side_effect=self.definition.side_effect,
            status=status,
            error_code=error_code,
            elapsed_ms=elapsed_ms,
            argument_keys=argument_keys(self.arguments),
            tool_type=self.tool.type,
        )


@dataclass(frozen=True, slots=True)
class Stop:
    """没调到服务就结束。noted：写进工具的 last_call_error。"""

    code: CallErrorCode
    message: str
    timeout: bool = False
    noted: bool = True


# 运行的剩余时间用完是运行的事，不记到工具的 last_call_error 上
DEADLINE_PASSED = Stop(
    CallErrorCode.TOOL_TIMEOUT, "调用超时：运行的剩余时间已经用完", timeout=True, noted=False
)


def failure_result(
    code: CallErrorCode, message: str, elapsed_ms: int, *, timeout: bool
) -> ToolCallResult:
    status: Literal["failed", "timeout"] = "timeout" if timeout else "failed"
    return ToolCallResult(
        status=status,
        text="",
        data=None,
        error_code=code.value,
        error_message=message,
        elapsed_ms=elapsed_ms,
        truncated=False,
    )


def _clip(text: str) -> str:
    if len(text) <= ERROR_MAX_LENGTH:
        return text
    return text[: ERROR_MAX_LENGTH - 1] + _ELLIPSIS


class CallEffects:
    def __init__(
        self,
        *,
        reader: Reader,
        audit: AuditSink,
        metrics: ExecutionMetrics,
        limits: CallLimits,
        claims: ClaimStore | None,
        resync_cooldown_seconds: int,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], datetime] = lambda: datetime.now(tz=UTC),
    ) -> None:
        self._reader = reader
        self._audit = audit
        self._metrics = metrics
        self._limits = limits
        self._claims = claims
        self._cooldown = resync_cooldown_seconds
        self._clock = clock
        self._wall = wall
        self._local_claims: dict[str, float] = {}
        self._pending: set[asyncio.Task[None]] = set()

    def elapsed_ms(self, started: float) -> int:
        """从 started 到现在的毫秒数；时钟和 ctx.deadline 是同一个。"""
        return max(0, int((self._clock() - started) * _MS_PER_SECOND))

    async def apply(self, record: CallRecord, ctx: ToolCallContext) -> None:
        if record.breaker is not None:
            breaker = self._limits.breaker(record.tool_id)
            if record.breaker:
                breaker.record_failure()
            else:
                breaker.record_success()
        seconds = record.elapsed_ms / _MS_PER_SECOND
        self._metrics.tool_call(
            record.tool_id,
            record.status,
            record.error_code,
            seconds,
            tool_type=record.tool_type,
        )
        await self._side_writes(record)
        if record.side_effect:
            await self._audit.record_detached(self._event(record, ctx))

    async def stopped(self, call: AcceptedCall, stop: Stop) -> ToolCallResult:
        """没调到服务就结束：组失败结果，记指标、审计，noted 的写 last_call_error；不动熔断。"""
        elapsed = self.elapsed_ms(call.started)
        result = failure_result(stop.code, stop.message, elapsed, timeout=stop.timeout)
        record = call.record(status=result.status, error_code=result.error_code, elapsed_ms=elapsed)
        note = stop.message if stop.noted else None
        await self.apply(dataclasses.replace(record, error_note=note), call.ctx)
        return result

    def interrupted(self, call: AcceptedCall) -> None:
        """调用中被取消（调用方随后把 CancelledError 抛出去）。"""
        elapsed = self.elapsed_ms(call.started)
        record = call.record(status=CANCELLED, error_code=CANCELLED_CODE, elapsed_ms=elapsed)
        self.cancelled(record, call.ctx)

    def cancelled(self, record: CallRecord, ctx: ToolCallContext) -> None:
        """调用中被取消：有副作用的照样记审计。当前任务已被取消，审计放到后台任务里写。"""
        self._metrics.tool_call(
            record.tool_id, record.status, record.error_code, 0.0, tool_type=record.tool_type
        )
        if not record.side_effect:
            return
        task = asyncio.get_running_loop().create_task(
            self._audit.record_detached(self._event(record, ctx))
        )
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    # ------------------------------------------------------------ 去重

    def _claim_locally(self, key: str, seconds: int) -> bool:
        now = self._clock()
        if len(self._local_claims) > _LOCAL_CLAIMS_PRUNE:
            self._local_claims = {k: v for k, v in self._local_claims.items() if v > now}
        if self._local_claims.get(key, 0.0) > now:
            return False
        self._local_claims[key] = now + seconds
        return True

    async def _claim(self, key: str, seconds: int) -> bool:
        """同一个键 seconds 秒内只有第一次返回 True。"""
        if self._claims is not None:
            try:
                return bool(await self._claims.set(key, "1", ex=seconds, nx=True))
            except Exception:
                logger.warning("toolhub.call.dedupe_unavailable", exc_info=True)
        return self._claim_locally(key, seconds)

    # ------------------------------------------------------------ 写库

    async def _side_writes(self, record: CallRecord) -> None:
        tool_id = record.tool_id
        note = record.error_note
        error_key = f"toolhub:call_error:{tool_id}"
        write_error = note is not None and await self._claim(error_key, CALL_ERROR_DEDUPE_SECONDS)
        resync_key = f"toolhub:resync:{tool_id}"
        resync = record.resync and await self._claim(resync_key, self._cooldown)
        if not (write_error or resync):
            return
        now = self._wall()
        try:
            async with self._reader.write() as repo:
                if write_error and note is not None:
                    await repo.mark_call_error(
                        tool_id, _clip(redact_text(note, record.secrets)), now
                    )
                if resync:
                    await repo.mark_resync(tool_id, now, self._cooldown)
        except Exception:
            logger.warning("toolhub.call.side_write_failed", exc_info=True, extra={"tool": tool_id})

    # ------------------------------------------------------------ 审计

    def _event(self, record: CallRecord, ctx: ToolCallContext) -> AuditEvent:
        summary: dict[str, Any] = {
            "run_id": ctx.run_id,
            "agent_id": ctx.agent_id,
            "agent_version_id": ctx.agent_version_id,
            "binding_id": record.binding_id,
            "operation": record.operation,
            "status": record.status,
            "elapsed_ms": record.elapsed_ms,
            "idempotency_key": ctx.idempotency_key[:IDEMPOTENCY_PREFIX_LENGTH],
            "argument_keys": list(record.argument_keys),
        }
        succeeded = record.status == "succeeded"
        return AuditEvent(
            action=AUDIT_ACTION,
            category=AUDIT_CATEGORY,
            outcome=AuditOutcome.SUCCESS if succeeded else AuditOutcome.FAILURE,
            resource_type=ResourceType.TOOL.value,
            resource_id=record.tool_id,
            resource_name=record.tool_name,
            summary=summary,
            error_code=record.error_code,
            actor=AuditActor(actor_id=ctx.user_id, actor_type=ActorType.USER),
        )
