"""换模型的迁移状态机（docs/design/knowledge-v1.md 第 9.1 节），全是纯函数。

接口动作（switch、rollback、retire、cancel、retry）和 worker 的推进（回填、补扫、校验）共用一张
转移表，不合法的转移一律抛 409 SPACE_MIGRATION_STATE。这里还放「什么状态该投递哪个任务」和
回填一页之后的去向，service、backfill、verify 都按这里判断，不各写一套。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from app.knowledge import task_names
from app.knowledge.enums import MIGRATION_FINISHED_STATUSES, MigrationStatus
from app.knowledge.errors import migration_state

__all__ = [
    "BACKFILL_STATUSES",
    "EVAL_METRICS_KEY",
    "OPEN_STATUSES",
    "REDISPATCH_TASKS",
    "RETIRABLE_STATUSES",
    "TRANSITIONS",
    "BackfillStep",
    "FollowUp",
    "MigrationEvent",
    "allowed",
    "backfill_followup",
    "backfill_step",
    "next_status",
    "purge_followup",
    "redispatch_task",
    "retired_space",
    "verify_followup",
]


class MigrationEvent(StrEnum):
    """接口动作与 worker 推进的事件。"""

    BACKFILL = "backfill"  # 回填认领一页：preparing / backfilling → backfilling
    VERIFY = "verify"  # 一整轮补扫都没写任何东西：backfilling → verifying
    FAIL = "fail"  # 向量化重试用完、评测连续失败：backfilling / verifying → failed
    INCOMPLETE = "incomplete"  # 校验或切换时发现新空间缺向量：verifying / ready → backfilling
    VERIFIED = "verified"  # 完整性与评测都做完：verifying → ready
    SWITCH = "switch"
    ROLLBACK = "rollback"
    RETIRE = "retire"
    CANCEL = "cancel"
    RETRY = "retry"


_S = MigrationStatus
_E = MigrationEvent
_CANCELABLE = (_S.PREPARING, _S.BACKFILLING, _S.VERIFYING, _S.READY, _S.FAILED)

TRANSITIONS: Mapping[tuple[MigrationStatus, MigrationEvent], MigrationStatus] = MappingProxyType(
    {
        (_S.PREPARING, _E.BACKFILL): _S.BACKFILLING,
        (_S.BACKFILLING, _E.BACKFILL): _S.BACKFILLING,
        (_S.BACKFILLING, _E.VERIFY): _S.VERIFYING,
        (_S.BACKFILLING, _E.FAIL): _S.FAILED,
        (_S.VERIFYING, _E.INCOMPLETE): _S.BACKFILLING,
        (_S.VERIFYING, _E.VERIFIED): _S.READY,
        (_S.VERIFYING, _E.FAIL): _S.FAILED,
        (_S.READY, _E.INCOMPLETE): _S.BACKFILLING,
        (_S.READY, _E.SWITCH): _S.SWITCHED,
        (_S.SWITCHED, _E.ROLLBACK): _S.ROLLED_BACK,
        (_S.SWITCHED, _E.RETIRE): _S.RETIRED,
        (_S.ROLLED_BACK, _E.RETIRE): _S.RETIRED,
        (_S.FAILED, _E.RETRY): _S.BACKFILLING,
        **{(status, _E.CANCEL): _S.CANCELED for status in _CANCELABLE},
    }
)

# 未结束的迁移占着知识库：同一个库同时只能有一个
OPEN_STATUSES: frozenset[MigrationStatus] = frozenset(_S) - MIGRATION_FINISHED_STATUSES
# 回填任务能认领的状态
BACKFILL_STATUSES: tuple[MigrationStatus, ...] = (_S.PREPARING, _S.BACKFILLING)
# 保留期里的状态：到期或由接口提前退役
RETIRABLE_STATUSES: tuple[MigrationStatus, ...] = (_S.SWITCHED, _S.ROLLED_BACK)
# eval_report 里新旧两个空间指标摘要的键：校验写入，强制切换的审计摘要从这里取
EVAL_METRICS_KEY = "metrics"
# 巡检补投（第 9.3 节）：租约过期、久未更新时，按状态补投对应的任务
REDISPATCH_TASKS: Mapping[MigrationStatus, str] = MappingProxyType(
    {
        _S.PREPARING: task_names.EMBED_BACKFILL_BATCH,
        _S.BACKFILLING: task_names.EMBED_BACKFILL_BATCH,
        _S.VERIFYING: task_names.VERIFY_SPACE_MIGRATION,
    }
)


def _as_status(status: MigrationStatus | str) -> MigrationStatus | None:
    try:
        return MigrationStatus(status)
    except ValueError:
        return None


def allowed(status: MigrationStatus | str, event: MigrationEvent) -> bool:
    """库里读出的状态是字符串；不认识的状态什么都不允许。"""
    current = _as_status(status)
    return current is not None and (current, event) in TRANSITIONS


def next_status(status: MigrationStatus | str, event: MigrationEvent) -> MigrationStatus:
    """转移后的状态；不合法时抛 409 SPACE_MIGRATION_STATE。"""
    current = _as_status(status)
    target = TRANSITIONS.get((current, event)) if current is not None else None
    if target is None:
        raise migration_state(f"当前状态 {status}，不能执行 {event.value}")
    return target


def redispatch_task(status: MigrationStatus | str) -> str | None:
    """巡检时这个状态该补投的任务名；不需要补投时为 None。"""
    current = _as_status(status)
    return REDISPATCH_TASKS.get(current) if current is not None else None


def retired_space(status: MigrationStatus | str, *, from_space_id: int, to_space_id: int) -> int:
    """退役时要清掉的空间，即知识库当前的 previous_space_id。

    切换后保留的是旧空间；回滚后服务空间回到旧空间，保留的是新空间。
    """
    current = _as_status(status)
    if current == _S.SWITCHED:
        return from_space_id
    if current == _S.ROLLED_BACK:
        return to_space_id
    raise migration_state(f"当前状态 {status}，没有处于保留期的空间")


class BackfillStep(StrEnum):
    """回填处理完一页之后的去向。"""

    CONTINUE = "continue"  # 这一轮还没扫完：游标已推进，接着扫下一页
    SWEEP = "sweep"  # 这一轮扫完了、写过东西：清空游标，再补扫一轮
    VERIFY = "verify"  # 一整轮从头扫到尾都没写任何东西：进入校验


def backfill_step(
    *, fetched: int, page_size: int, round_started: bool, written: int
) -> BackfillStep:
    """round_started：这一页是从游标为空处取的，即这一页就是本轮的开头。

    本轮写没写过东西只在「本轮就这一页」时确知；跨页的轮次按写过算，多补扫一轮，不会提前进校验。
    """
    if fetched >= page_size:
        return BackfillStep.CONTINUE
    if round_started and written == 0:
        return BackfillStep.VERIFY
    return BackfillStep.SWEEP


@dataclass(frozen=True, slots=True)
class FollowUp:
    """提交之后要投递的任务：先提交、再投递，投递失败由巡检补上。"""

    name: str
    args: tuple[str | int, ...]
    countdown: float | None = None


def backfill_followup(migration_id: uuid.UUID, *, countdown: float | None = None) -> FollowUp:
    return FollowUp(task_names.EMBED_BACKFILL_BATCH, (str(migration_id),), countdown)


def verify_followup(migration_id: uuid.UUID, *, countdown: float | None = None) -> FollowUp:
    return FollowUp(task_names.VERIFY_SPACE_MIGRATION, (str(migration_id),), countdown)


def purge_followup(kb_id: uuid.UUID, space_id: int) -> FollowUp:
    return FollowUp(task_names.PURGE_SPACE_VECTORS, (str(kb_id), space_id))
