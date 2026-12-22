"""开始执行前的准备（docs/design/agent-v1.md 第 2.5、13.4、14.1、15.3、15.5、17 节）。

一次读库会话里做完：取快照、运行时复查、读发起人、取调试会话的历史和会话变量；
然后编译执行计划，初始化变量池（系统变量、会话变量、开始节点的输入）。
哪一步不通过就抛 SetupError，引擎让运行失败。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import service as agent_service
from app.agent.dsl import (
    NS_CONV,
    NS_START,
    NS_SYS,
    START_NODE_ID,
    ConversationVariable,
    Snapshot,
    StartNode,
    migrate_graph,
)
from app.agent.enums import AgentKind
from app.core.errors import AppError
from app.iam.principal import Principal, StorePrincipalLoader
from app.iam.repo import SqlAlchemyIamStore
from app.model_hub.domain import UsagePurpose
from app.runtime.engine.context import (
    HistoryTurn,
    NodeError,
    NodeExecutionError,
    PlannedNode,
    RunMeta,
)
from app.runtime.engine.plan import ExecutionPlan, PlanError, compile_plan, node_of
from app.runtime.engine.pool import VariablePool, value_matches
from app.runtime.engine.runs import ClaimedRun, load_debug_conversation, load_debug_history
from app.runtime.enums import RunErrorCode

if TYPE_CHECKING:
    from app.runtime.engine import EngineDeps

__all__ = [
    "PLATFORM_TIMEZONE",
    "Initiator",
    "PreparedRun",
    "SetupError",
    "build_meta",
    "initial_pool",
    "load_initiator",
    "prepare_run",
    "system_values",
]

# sys.today、sys.now 按平台时区（第 2.5 节）；平台还没有时区配置，和用量统计的默认时区一致
PLATFORM_TIMEZONE = ZoneInfo("Asia/Shanghai")
CHAT_QUERY = "query"
CHAT_FILES = "files"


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
class PreparedRun:
    run: ClaimedRun
    snapshot: Snapshot
    meta: RunMeta
    plan: ExecutionPlan
    pool: VariablePool
    history: tuple[HistoryTurn, ...]


async def prepare_run(
    run: ClaimedRun, deps: EngineDeps, *, now: datetime | None = None
) -> PreparedRun:
    async with deps.session_factory() as session:
        snapshot = await _snapshot_of(session, run)
        denied = await deps.access_check(session, snapshot)
        if denied is not None:
            raise SetupError(denied)
        initiator = await load_initiator(session, run.created_by)
        history, conversation = await _debug_session(session, run)
    try:
        plan = compile_plan(snapshot.graph)
    except PlanError as exc:
        raise _setup_error(RunErrorCode.INTERNAL_ERROR, str(exc)) from exc
    sys_values = system_values(run, initiator, now or datetime.now(tz=UTC))
    try:
        pool = initial_pool(plan, sys_values, conversation, run.inputs)
    except NodeExecutionError as exc:
        raise _setup_error(exc.code, exc.message) from exc
    return PreparedRun(
        run=run,
        snapshot=snapshot,
        meta=build_meta(run, initiator),
        plan=plan,
        pool=pool,
        history=history,
    )


async def _snapshot_of(session: AsyncSession, run: ClaimedRun) -> Snapshot:
    """调试运行的快照在 state.snapshot；正式运行经 agent.service 取（graph 已升级）。"""
    snapshot = _debug_snapshot(run) if run.debug else await _published_snapshot(session, run)
    if snapshot.kind != run.kind:
        raise _setup_error(RunErrorCode.INTERNAL_ERROR, "快照的类型和运行不一致")
    return snapshot


def _debug_snapshot(run: ClaimedRun) -> Snapshot:
    raw = run.snapshot
    if raw is None:
        raise _setup_error(RunErrorCode.INTERNAL_ERROR, "调试运行缺少临时快照")
    try:
        return Snapshot.model_validate({**raw, "graph": migrate_graph(raw["graph"])})
    except (KeyError, TypeError, ValueError) as exc:
        raise _setup_error(RunErrorCode.INTERNAL_ERROR, "调试运行的临时快照不能解析") from exc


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
    """对话型的调试运行沿用同一调试会话的历史和会话变量；正式运行的会话在 M5。"""
    if not run.debug or run.kind != AgentKind.CHAT:
        return (), {}
    history = await load_debug_history(session, run)
    conversation = await load_debug_conversation(session, run)
    return history, conversation


def _conversation_id(run: ClaimedRun) -> str | None:
    """对话型的会话 ID；调试运行是调试会话 ID（第 2.5 节）。"""
    session_id = run.debug_session_id if run.debug else run.conversation_id
    return None if session_id is None else str(session_id)


def _purpose(run: ClaimedRun) -> UsagePurpose:
    """计量用途（第 15.5 节）：调试一律 agent_debug，正式运行按类型。"""
    if run.debug:
        return UsagePurpose.AGENT_DEBUG
    return UsagePurpose.CHAT if run.kind == AgentKind.CHAT else UsagePurpose.AGENT_TASK


def build_meta(run: ClaimedRun, initiator: Initiator) -> RunMeta:
    version_id = run.agent_version_id
    return RunMeta(
        run_id=str(run.id),
        agent_id=str(run.agent_id),
        agent_version_id=None if version_id is None else str(version_id),
        kind=run.kind,
        debug=run.debug,
        principal=initiator.principal,
        department_id=initiator.department_id,
        conversation_id=_conversation_id(run),
        purpose=_purpose(run),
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


def _conversation_value(variable: ConversationVariable, stored: Mapping[str, Any]) -> Any:
    """沿用上一轮的值；没有、或者类型已经和声明对不上（草稿改过），就用声明的默认值。"""
    if variable.name in stored and value_matches(stored[variable.name], variable.type):
        return stored[variable.name]
    return None if variable.default is None else variable.default.value


def _start_values(start: PlannedNode, inputs: Mapping[str, Any]) -> dict[str, Any]:
    """开始节点的输出：创建运行时已按声明校验过 inputs，没填的用字段的默认值。"""
    config = node_of(start, StartNode).config
    defaults = {
        field.name: field.default.value
        for field in config.inputs
        if field.name and field.default is not None
    }
    fixed: dict[str, Any] = {CHAT_QUERY: "", CHAT_FILES: []}
    values: dict[str, Any] = {}
    for decl in start.outputs:
        if decl.name in inputs:
            values[decl.name] = inputs[decl.name]
        else:
            values[decl.name] = defaults.get(decl.name, fixed.get(decl.name))
    return values


def initial_pool(
    plan: ExecutionPlan,
    sys_values: Mapping[str, Any],
    conversation: Mapping[str, Any],
    inputs: Mapping[str, Any],
) -> VariablePool:
    pool = VariablePool()
    for name, value in sys_values.items():
        pool.put(NS_SYS, name, value)
    for variable in plan.conversation:
        if variable.name:
            pool.put(NS_CONV, variable.name, _conversation_value(variable, conversation))
    start = plan.nodes.get(START_NODE_ID)
    if start is not None:
        for name, value in _start_values(start, inputs).items():
            pool.put(NS_START, name, value)
    return pool
