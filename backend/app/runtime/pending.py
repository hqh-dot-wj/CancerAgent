"""待处理项的处理（docs/design/agent-v1.md 第 5.3、14.7、19 节）。

接口（submit_confirmations、submit_human_input）：

1. 能看到这次运行（visible_run 已查）但不是发起人：403，记一条拒绝审计；
2. 加分布式锁 run:{id}（和另一个请求、巡检互斥），在请求的会话里锁行读运行：已结束 409
   RUN_ALREADY_ENDED，不在暂停 409 RUN_NOT_PAUSED；
3. 待处理项不在了、类型不对、同一项给了两次、已过截止时间（留给巡检按超时处理）：409
   PENDING_ITEM_NOT_FOUND；人工输入按表单校验（pending_form.py），不合法 400 HUMAN_INPUT_INVALID；
4. 处理结果写进 run.state.resolutions，从 pending 里去掉，每项记一条审计（参数、表单值不进摘要），
   和写入在同一个事务里；
5. 还有剩下的就返回剩下的。全部处理完时写入的同一条带条件的 UPDATE（WHERE status = 'paused'）
   改回 running、写心跳，提交后启动恢复：对话型在当前 api 进程的后台协程里跑，任务型投递到 worker
   （ApiRuntime.launch；engine.start 认得出等恢复的运行，同 engine.resume）。

巡检（expire_run，runtime/tasks.py 每分钟调）：锁上以后把过了截止时间的项按超时处理——确认按拒绝
（approved = false、timed_out），人工输入走 timeout 出口——写入同一条路径，全部处理完由调用方
投递恢复。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.enums import AgentKind
from app.core.audit import ActorType, AuditActor, AuditEvent, AuditSink
from app.core.locking import DistributedLockManager, LockAcquireError
from app.iam.deps import record_denial
from app.iam.permissions import ResourceType
from app.iam.principal import Principal
from app.iam.resources import BoundResources
from app.runtime import repo
from app.runtime.deps import ApiRuntime
from app.runtime.engine.events import HumanInputItem, PendingItem, ToolConfirmationItem
from app.runtime.engine.pause_state import (
    PauseStateError,
    StoredResolution,
    pending_state,
    resolutions_state,
    stored_pending,
    stored_resolutions,
)
from app.runtime.enums import TERMINAL_RUN_STATUSES, RunStatus
from app.runtime.errors import (
    not_run_initiator,
    pending_item_not_found,
    run_already_ended,
    run_not_found,
    run_not_paused,
)
from app.runtime.pending_form import form_values
from app.runtime.repo import PendingWrite
from app.runtime.schemas import ConfirmationsIn, HumanInputSubmitIn
from app.runtime.tables import RunTable

__all__ = [
    "AUDIT_CATEGORY",
    "Resolved",
    "Submitter",
    "expire_run",
    "expired_items",
    "lock_name",
    "settle",
    "submit_confirmations",
    "submit_human_input",
]

logger = logging.getLogger(__name__)

AUDIT_CATEGORY = "runtime"
CONFIRMATION_ACTION = "runtime.confirmation"
HUMAN_INPUT_ACTION = "runtime.human_input"
TIMEOUT_ACTION = "timeout"
# 接口等锁最多这么久（另一个请求或巡检正在处理同一次运行）；锁的过期时间兜底进程退出
LOCK_WAIT_SECONDS = 5.0
LOCK_TTL_SECONDS = 30

SessionFactory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True, slots=True)
class Resolved:
    """处理掉的一项：原来的待处理项和它的处理结果。"""

    item: PendingItem
    resolution: StoredResolution


@dataclass(frozen=True, slots=True)
class Submitter:
    """接口这一侧处理待处理项要的东西；request 用于拒绝审计的路径和限流。"""

    request: Request
    session: AsyncSession
    principal: Principal
    audit: AuditSink
    resources: BoundResources
    locks: DistributedLockManager
    runtime: ApiRuntime


# 从运行此刻的待处理项里挑出这次处理的：(待处理项, 数据库此刻的时间) → 处理掉的
Resolve = Callable[[Sequence[PendingItem], datetime], list[Resolved]]


def lock_name(run_id: uuid.UUID) -> str:
    return f"run:{run_id}"


def settle(
    state: Mapping[str, Any], resolved: Sequence[Resolved]
) -> tuple[PendingWrite, list[PendingItem]]:
    """把处理结果并进 run.state：pending 去掉处理掉的，resolutions 加上它们。返回写入和剩下的。"""
    done = {entry.item.item_id for entry in resolved}
    remaining = [item for item in stored_pending(state) if item.item_id not in done]
    merged = dict(stored_resolutions(state))
    merged.update({entry.item.item_id: entry.resolution for entry in resolved})
    write = PendingWrite(
        pending=pending_state(remaining),
        resolutions=resolutions_state(merged),
        deadline=min((item.deadline_at for item in remaining), default=None),
    )
    return write, remaining


# ---------------------------------------------------------------- 接口


async def submit_confirmations(
    sub: Submitter, row: RunTable, body: ConfirmationsIn
) -> list[PendingItem]:
    """处理工具确认，返回剩下的待处理项。"""

    def resolve(pending: Sequence[PendingItem], now: datetime) -> list[Resolved]:
        items = {item.item_id: item for item in pending}
        resolved: list[Resolved] = []
        for decision in body.decisions:
            item = items.pop(decision.item_id, None)
            if not isinstance(item, ToolConfirmationItem) or item.deadline_at <= now:
                raise pending_item_not_found()
            resolved.append(Resolved(item, StoredResolution(approved=decision.approved)))
        return resolved

    return await _submit(sub, row, resolve)


async def submit_human_input(
    sub: Submitter, row: RunTable, body: HumanInputSubmitIn
) -> list[PendingItem]:
    """提交人工输入，返回剩下的待处理项。"""

    def resolve(pending: Sequence[PendingItem], now: datetime) -> list[Resolved]:
        item = next((item for item in pending if item.item_id == body.item_id), None)
        if not isinstance(item, HumanInputItem) or item.deadline_at <= now:
            raise pending_item_not_found()
        values = form_values(item.form, body.action_id, body.values)
        return [Resolved(item, StoredResolution(action_id=body.action_id, values=values))]

    return await _submit(sub, row, resolve)


async def _submit(sub: Submitter, row: RunTable, resolve: Resolve) -> list[PendingItem]:
    await _ensure_initiator(sub, row)
    async with sub.locks.acquire(
        lock_name(row.id), ttl_seconds=LOCK_TTL_SECONDS, wait_timeout_seconds=LOCK_WAIT_SECONDS
    ):
        locked = await repo.lock_run(sub.session, row.id)
        if locked is None:
            raise run_not_found()
        current, now = locked
        _ensure_paused(current)
        resolved = resolve(_pending_of(current), now)
        write, remaining = settle(current.state, resolved)
        if not await repo.write_pending(sub.session, row.id, write):
            raise run_not_paused()
        await _record(sub, current, resolved)
        # 先提交再启动恢复：引擎用自己的会话认领，读不到没提交的行
        await sub.session.commit()
    if write.resumes:
        await sub.runtime.launch(row.id, AgentKind(row.kind))
    return remaining


async def _agent_name(sub: Submitter, row: RunTable) -> str | None:
    resolver = sub.resources.resolver(ResourceType.AGENT)
    ref = await resolver.get_resource(str(row.agent_id)) if resolver is not None else None
    return None if ref is None else ref.name


async def _ensure_initiator(sub: Submitter, row: RunTable) -> None:
    """只有发起人能处理（第 5.3 节）；有 logs 能看到运行的别人 403，记拒绝审计。"""
    if row.created_by == sub.principal.user_id:
        return
    error = not_run_initiator()
    await record_denial(
        sub.request,
        sub.audit,
        sub.principal,
        error_code=error.code,
        resource_type=ResourceType.AGENT.value,
        resource_id=str(row.agent_id),
        resource_name=await _agent_name(sub, row),
    )
    raise error


def _ensure_paused(row: RunTable) -> None:
    status = RunStatus(row.status)
    if status in TERMINAL_RUN_STATUSES:
        raise run_already_ended()
    if status != RunStatus.PAUSED:
        raise run_not_paused()


def _pending_of(row: RunTable) -> list[PendingItem]:
    try:
        return stored_pending(row.state)
    except PauseStateError:
        logger.error("运行的待处理项不能解析：%s", row.id)
        raise pending_item_not_found() from None


def _summary(row: RunTable, entry: Resolved) -> tuple[str, dict[str, Any]]:
    """审计的动作和摘要（第 19 节）：工具调用的参数、表单的值不进摘要。"""
    item = entry.item
    base: dict[str, Any] = {"run_id": str(row.id), "node_id": item.node_id}
    if isinstance(item, ToolConfirmationItem):
        tool = item.tool
        base.update(
            binding_id=tool.binding_id,
            tool=tool.tool_name or tool.title,
            operation=tool.operation,
            approved=bool(entry.resolution.approved),
        )
        return CONFIRMATION_ACTION, base
    base["action"] = entry.resolution.action_id
    return HUMAN_INPUT_ACTION, base


async def _record(sub: Submitter, row: RunTable, resolved: Sequence[Resolved]) -> None:
    """每项一条审计，和写入同一个事务。"""
    principal = sub.principal
    actor = AuditActor(
        actor_id=principal.user_id,
        actor_type=ActorType.USER,
        actor_name=principal.display_name,
        ip=principal.client_ip,
        user_agent=principal.user_agent,
    )
    name = await _agent_name(sub, row)
    for entry in resolved:
        action, summary = _summary(row, entry)
        event = AuditEvent(
            action=action,
            category=AUDIT_CATEGORY,
            resource_type=ResourceType.AGENT.value,
            resource_id=str(row.agent_id),
            resource_name=name,
            summary=summary,
            actor=actor,
        )
        await sub.audit.record(event)


# ---------------------------------------------------------------- 巡检


def expired_items(pending: Sequence[PendingItem], now: datetime) -> list[Resolved]:
    """到了截止时间的项按超时处理：确认按拒绝，人工输入走 timeout 出口。"""
    resolved: list[Resolved] = []
    for item in pending:
        if item.deadline_at > now:
            continue
        if isinstance(item, ToolConfirmationItem):
            resolution = StoredResolution(approved=False, timed_out=True)
        else:
            resolution = StoredResolution(action_id=TIMEOUT_ACTION, timed_out=True)
        resolved.append(Resolved(item, resolution))
    return resolved


async def _expire_locked(factory: SessionFactory, run_id: uuid.UUID) -> bool:
    async with factory() as session:
        locked = await repo.lock_run(session, run_id, skip_locked=True)
        if locked is None or locked[0].status != RunStatus.PAUSED.value:
            return False
        row, now = locked
        resolved = expired_items(stored_pending(row.state), now)
        if not resolved:
            return False
        write, _remaining = settle(row.state, resolved)
        written = await repo.write_pending(session, run_id, write)
        await session.commit()
    return written and write.resumes


async def expire_run(
    factory: SessionFactory, locks: DistributedLockManager, run_id: uuid.UUID
) -> bool:
    """一次运行里过了截止时间的项按超时处理。返回是否全部处理完、改回了 running（要投递恢复）。

    接口正在处理这次运行（锁着）时跳过，下一分钟再看；现场坏了只记日志。
    """
    try:
        async with locks.acquire(lock_name(run_id), ttl_seconds=LOCK_TTL_SECONDS):
            return await _expire_locked(factory, run_id)
    except LockAcquireError:
        return False
    except PauseStateError:
        logger.error("暂停的运行的待处理项不能解析，巡检跳过：%s", run_id)
        return False
