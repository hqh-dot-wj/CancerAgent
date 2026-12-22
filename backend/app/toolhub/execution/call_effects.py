"""call_operation 收尾的附带动作（docs/design/toolhub-v1.md 4.3、4.5、第 10 节，归 B2）。

- 熔断：只有到了服务那一步的结果才算；连接失败、5xx、超时记一次失败，其余记成功（连续计数清零）；
- last_call_error：操作确认可调用以后的失败都写（参数不合法、限流、并发已满、熔断、地址被拦、
  凭据解不开、服务返回的各种失败、超时）。同一工具 1 分钟最多写一次：Redis 的 SET NX EX 去重，
  没有 Redis 或 Redis 出错时按进程去重。写库前先脱敏，截到 512 个字符；
- 排同步：结果要求排同步（未知工具、-32602、连续两次 HeaderMismatch）时，把工具的 next_sync_at
  提前到现在，由 B1 的同步任务去取列表。同一工具至少隔 TOOLHUB_RESYNC_COOLDOWN_SECONDS：
  Redis 键去重，库里再按 last_synced_at 挡一次；
- 审计：有副作用的操作每次调用都记 toolhub.operation.call（成功、失败，调用中被取消的也记），
  用 record_detached，summary 不放参数值和凭据，只放参数的键名；
- 指标：ap_tool_executions_total、ap_toolhub_call_duration_seconds、ap_toolhub_call_errors_total。

写库、写审计出错只记日志，不影响已经得到的调用结果。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.audit import ActorType, AuditActor, AuditEvent, AuditOutcome, AuditSink
from app.core.crypto import redact_text
from app.iam.permissions import ResourceType
from app.toolhub.execution.limits import CallLimits, ClaimStore
from app.toolhub.execution.metrics import ExecutionMetrics
from app.toolhub.execution.reading import Reader
from app.toolhub.service import ToolCallContext
from app.toolhub.tables import ERROR_MAX_LENGTH

__all__ = [
    "ARGUMENT_KEYS_MAX",
    "AUDIT_ACTION",
    "CALL_ERROR_DEDUPE_SECONDS",
    "CallEffects",
    "CallRecord",
    "argument_keys",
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


def argument_keys(arguments: object) -> tuple[str, ...]:
    """审计里的参数键名：排序、去重，最多 50 个，每个最长 64 个字符。"""
    if not isinstance(arguments, Mapping):
        return ()
    keys = sorted({str(key)[:ARGUMENT_KEY_MAX_CHARS] for key in arguments})
    return tuple(keys[:ARGUMENT_KEYS_MAX])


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

    async def apply(self, record: CallRecord, ctx: ToolCallContext) -> None:
        if record.breaker is not None:
            breaker = self._limits.breaker(record.tool_id)
            if record.breaker:
                breaker.record_failure()
            else:
                breaker.record_success()
        seconds = record.elapsed_ms / _MS_PER_SECOND
        self._metrics.tool_call(record.tool_id, record.status, record.error_code, seconds)
        await self._side_writes(record)
        if record.side_effect:
            await self._audit.record_detached(self._event(record, ctx))

    def cancelled(self, record: CallRecord, ctx: ToolCallContext) -> None:
        """调用中被取消：有副作用的照样记审计。当前任务已被取消，审计放到后台任务里写。"""
        self._metrics.tool_call(record.tool_id, record.status, record.error_code, 0.0)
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
