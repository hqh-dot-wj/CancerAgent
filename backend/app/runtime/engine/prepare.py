"""开始执行前的准备（docs/design/agent-v1.md 第 2.5、13.4、14.1、15.3、15.5、17 节）。

一次读库会话里做完：取快照、运行时复查、读发起人、取调试会话的历史和会话变量；
然后按调试方式编译执行计划、初始化变量池（engine/modes.py）。
哪一步不通过就抛 SetupError，引擎让运行失败。

暂停后恢复（prepare_resume，第 14.7 节）：快照、发起人、调试会话的历史照样取；变量池、图上的进度和
暂停的现场从 run.state 读回来。不再做运行时复查（第 13.4 节在开始时做过）。

子流程、智能体工具（第 28.4、28.5 节）：快照的 subflows 进 RunMeta，各版本的输入输出
（describe_versions）同一次会话里一起取好，没有调用点时不查。子运行（engine/children.py）多带一份
Lineage：父运行、深度和计量用途取自它，其余照常从子运行自己的行里读。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import service as agent_service
from app.agent.dsl import Snapshot
from app.agent.enums import AgentKind
from app.agent.service import AgentIo
from app.core.errors import AppError
from app.iam.principal import Principal, StorePrincipalLoader
from app.iam.repo import SqlAlchemyIamStore
from app.model_hub.domain import UsagePurpose
from app.runtime.engine.context import HistoryTurn, NodeError, NodeExecutionError, RunMeta
from app.runtime.engine.modes import (
    ResumeStateError,
    StartPoint,
    history_cutoff,
    initial_pool,
    plan_of,
    start_point,
)
from app.runtime.engine.pause_state import Carried, PauseStateError, carried_from
from app.runtime.engine.plan import ExecutionPlan, PlanError
from app.runtime.engine.pool import VariablePool
from app.runtime.engine.progress import Resume, is_pool_state
from app.runtime.engine.runs import (
    POOL_STATE_KEY,
    ClaimedRun,
    ResumedRun,
    load_debug_conversation,
    load_debug_history,
)
from app.runtime.enums import DebugMode, RunErrorCode
from app.runtime.snapshots import parse_debug_snapshot

if TYPE_CHECKING:
    from app.runtime.engine import EngineDeps

__all__ = [
    "PLATFORM_TIMEZONE",
    "Initiator",
    "Lineage",
    "PreparedRun",
    "SetupError",
    "build_meta",
    "initial_pool",
    "load_initiator",
    "prepare_resume",
    "prepare_run",
    "system_values",
]

# sys.today、sys.now 按平台时区（第 2.5 节）；平台还没有时区配置，和用量统计的默认时区一致
PLATFORM_TIMEZONE = ZoneInfo("Asia/Shanghai")


class SetupError(Exception):
    """开始执行前就不能运行：运行直接失败，错误写进 run 并发 run.error。"""

    def __init__(self, error: NodeError) -> None:
        super().__init__(error.message)
        self.error = error


def _setup_error(code: RunErrorCode, message: str) -> SetupError:
    return SetupError(NodeError(code, message))


@dataclass(frozen=True, slots=True)
class Initiator:
    """发起人：principal 给检索过滤和计量用，部门给系统变量和计量归属用。"""

    principal: Principal
    department_id: str | None
    department_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Lineage:
    """调用关系（第 28.5 节）。顶层运行没有父运行、深度为 0、计量用途按自己的运行；
    子运行的深度比父运行多 1，计量用途同父运行。"""

    parent_run_id: str | None
    call_depth: int
    purpose: UsagePurpose


@dataclass(frozen=True, slots=True)
class PreparedRun:
    run: ClaimedRun
    snapshot: Snapshot
    meta: RunMeta
    plan: ExecutionPlan
    pool: VariablePool
    history: tuple[HistoryTurn, ...]
    # 从这里往下跑：按基准运行的进度接着调度；暂停恢复：按暂停时的进度（carried.resume）
    resume: Resume | None = None
    # 暂停恢复：从上一段接过来的现场
    carried: Carried | None = None


async def prepare_run(
    run: ClaimedRun,
    deps: EngineDeps,
    *,
    now: datetime | None = None,
    lineage: Lineage | None = None,
) -> PreparedRun:
    async with deps.session_factory() as session:
        snapshot = await _snapshot_of(session, run)
        denied = await deps.access_check(session, snapshot, str(run.agent_id))
        if denied is not None:
            raise SetupError(denied)
        initiator = await load_initiator(session, run.created_by)
        history, conversation = await _debug_session(session, run)
        targets = await _targets(session, snapshot)
    sys_values = system_values(run, initiator, now or datetime.now(tz=UTC))
    start = _start_point(run, snapshot, sys_values, conversation)
    return PreparedRun(
        run=run,
        snapshot=snapshot,
        meta=build_meta(run, initiator, snapshot, targets=targets, lineage=lineage),
        plan=start.plan,
        pool=start.pool,
        history=history,
        resume=start.resume,
    )


async def prepare_resume(resumed: ResumedRun, deps: EngineDeps) -> PreparedRun:
    run = resumed.run
    async with deps.session_factory() as session:
        snapshot = await _snapshot_of(session, run)
        initiator = await load_initiator(session, run.created_by)
        history, _conversation = await _debug_session(session, run)
        targets = await _targets(session, snapshot)
    carried, plan, pool = _resumed_point(resumed, snapshot)
    return PreparedRun(
        run=run,
        snapshot=snapshot,
        meta=build_meta(run, initiator, snapshot, targets=targets),
        plan=plan,
        pool=pool,
        history=history,
        resume=carried.resume,
        carried=carried,
    )


def _resumed_point(
    resumed: ResumedRun, snapshot: Snapshot
) -> tuple[Carried, ExecutionPlan, VariablePool]:
    """暂停的现场、执行计划（同开始时）、暂停时的变量池；读不回来按内部错误让运行失败。"""
    stored = resumed.state.get(POOL_STATE_KEY)
    try:
        carried = carried_from(resumed.state, resumed.usage)
        plan = plan_of(resumed.run, snapshot.graph)
        if not is_pool_state(stored):
            raise PauseStateError("暂停时的变量池不能解析")
        pool = VariablePool.from_state(stored)
    except (PauseStateError, PlanError, ResumeStateError) as exc:
        raise _setup_error(RunErrorCode.INTERNAL_ERROR, str(exc)) from exc
    except NodeExecutionError as exc:
        raise _setup_error(exc.code, exc.message) from exc
    return carried, plan, pool


def _start_point(
    run: ClaimedRun,
    snapshot: Snapshot,
    sys_values: Mapping[str, Any],
    conversation: Mapping[str, Any],
) -> StartPoint:
    try:
        return start_point(run, snapshot.graph, sys_values, conversation)
    except (PlanError, ResumeStateError) as exc:
        raise _setup_error(RunErrorCode.INTERNAL_ERROR, str(exc)) from exc
    except NodeExecutionError as exc:
        raise _setup_error(exc.code, exc.message) from exc


async def _snapshot_of(session: AsyncSession, run: ClaimedRun) -> Snapshot:
    """调试运行的快照在 state.snapshot；正式运行经 agent.service 取（graph 已升级）。"""
    snapshot = _debug_snapshot(run) if run.debug else await _published_snapshot(session, run)
    if snapshot.kind != run.kind:
        raise _setup_error(RunErrorCode.INTERNAL_ERROR, "快照的类型和运行不一致")
    return snapshot


def _debug_snapshot(run: ClaimedRun) -> Snapshot:
    if run.snapshot is None:
        raise _setup_error(RunErrorCode.INTERNAL_ERROR, "调试运行缺少临时快照")
    snapshot = parse_debug_snapshot(run.snapshot)
    if snapshot is None:
        raise _setup_error(RunErrorCode.INTERNAL_ERROR, "调试运行的临时快照不能解析")
    return snapshot


async def _published_snapshot(session: AsyncSession, run: ClaimedRun) -> Snapshot:
    if run.agent_version_id is None:
        raise _setup_error(RunErrorCode.INTERNAL_ERROR, "正式运行缺少版本")
    try:
        compiled = await agent_service.load_published_snapshot(
            session, str(run.agent_id), version_id=str(run.agent_version_id)
        )
    except AppError as exc:
        # 排队期间智能体被删除：和资源被删一样，要重新发布（换个智能体）才能再跑
        message = "智能体或这个版本已经不存在"
        raise _setup_error(RunErrorCode.REPUBLISH_REQUIRED, message) from exc
    return compiled.snapshot


async def load_initiator(session: AsyncSession, user_id: str) -> Initiator:
    """发起人的 Principal（第 13.4 节）和直属部门；部门按排序取，第一个作计量归属。"""
    store = SqlAlchemyIamStore(session)
    principal = await StorePrincipalLoader(store).load_principal(user_id)
    if principal is None:
        raise _setup_error(RunErrorCode.INTERNAL_ERROR, "发起人的账号不存在或已停用")
    groups = (await store.list_groups_for_users([user_id])).get(user_id, [])
    return Initiator(
        principal=principal,
        department_id=groups[0].id if groups else None,
        department_names=tuple(group.name for group in groups),
    )


async def _debug_session(
    session: AsyncSession, run: ClaimedRun
) -> tuple[tuple[HistoryTurn, ...], dict[str, Any]]:
    """对话型的调试运行沿用同一调试会话的历史和会话变量；正式运行的会话在 M5。

    从这里往下跑重跑的是基准运行那一轮：历史截到那一轮之前，会话变量在起点的变量池里。
    """
    if not run.debug or run.kind != AgentKind.CHAT:
        return (), {}
    history = await load_debug_history(session, run, before=history_cutoff(run))
    if run.debug_mode == DebugMode.FROM_NODE:
        return history, {}
    return history, await load_debug_conversation(session, run)


def _conversation_id(run: ClaimedRun) -> str | None:
    """对话型的会话 ID；调试运行是调试会话 ID（第 2.5 节）。"""
    session_id = run.debug_session_id if run.debug else run.conversation_id
    return None if session_id is None else str(session_id)


def _purpose(run: ClaimedRun) -> UsagePurpose:
    """计量用途（第 15.5 节）：调试一律 agent_debug，正式运行按类型。"""
    if run.debug:
        return UsagePurpose.AGENT_DEBUG
    return UsagePurpose.CHAT if run.kind == AgentKind.CHAT else UsagePurpose.AGENT_TASK


async def _targets(session: AsyncSession, snapshot: Snapshot) -> dict[str, AgentIo]:
    """subflows 里各版本的输入输出，一次查询；智能体已删除的版本不在结果里（调到时失败）。"""
    version_ids = sorted(set(snapshot.subflows.values()))
    if not version_ids:
        return {}
    return await agent_service.describe_versions(session, version_ids)


def build_meta(
    run: ClaimedRun,
    initiator: Initiator,
    snapshot: Snapshot,
    *,
    targets: Mapping[str, AgentIo] | None = None,
    lineage: Lineage | None = None,
) -> RunMeta:
    """bindings、subflows 取自快照；父运行、深度、计量用途取自 lineage，不给就是顶层运行。"""
    version_id = run.agent_version_id
    calls = lineage if lineage is not None else Lineage(None, 0, _purpose(run))
    return RunMeta(
        run_id=str(run.id),
        agent_id=str(run.agent_id),
        agent_version_id=None if version_id is None else str(version_id),
        kind=run.kind,
        debug=run.debug,
        principal=initiator.principal,
        department_id=initiator.department_id,
        conversation_id=_conversation_id(run),
        purpose=calls.purpose,
        bindings=dict(snapshot.bindings),
        subflows=dict(snapshot.subflows),
        call_depth=calls.call_depth,
        parent_run_id=calls.parent_run_id,
        targets=dict(targets or {}),
    )


def system_values(run: ClaimedRun, initiator: Initiator, now: datetime) -> dict[str, Any]:
    """系统变量（第 2.5 节）；键和 app.agent.dsl.SYS_VARIABLES 一致。"""
    local = now.astimezone(PLATFORM_TIMEZONE)
    return {
        "user_id": initiator.principal.user_id,
        "user_name": initiator.principal.display_name,
        "department_names": list(initiator.department_names),
        "agent_id": str(run.agent_id),
        "run_id": str(run.id),
        "conversation_id": _conversation_id(run) or "",
        "today": local.date().isoformat(),
        "now": local.isoformat(timespec="seconds"),
    }
