"""三种调试方式的执行起点（docs/design/agent-v1.md 第 14.3、17 节）：执行计划、初始变量池，
以及要不要按存下的进度接着调度。正式运行和完整调试运行一样走 full。

- full：整张图；变量池是系统变量、会话变量和开始节点的输入；
- single_node：计划里只有选中的节点（容器连同它的内部）；变量池是系统变量、会话变量和
  node_inputs（键是「命名空间.名字」）。会话变量填了的盖过会话里的值，节点用到的其余变量
  （容器含内部节点从容器外取的）没填的是 null；
- from_node：整张图；变量池是 run.state.resume 里沿用的那份，系统变量重算，
  会话变量按当前声明再校一遍；开始节点要重跑时按 run.inputs（建运行时抄自基准运行）重新填。
  沿用的节点直接记为完成，选中的节点直接就绪。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.agent.dsl import (
    NS_CONV,
    NS_START,
    NS_SYS,
    START_NODE_ID,
    ConversationVariable,
    Graph,
    StartNode,
)
from app.runtime.engine.context import PlannedNode
from app.runtime.engine.plan import (
    ExecutionPlan,
    compile_plan,
    node_of,
    outer_refs,
    single_node_plan,
)
from app.runtime.engine.pool import VariablePool, value_matches
from app.runtime.engine.progress import Resume, ResumePoint
from app.runtime.engine.runs import ClaimedRun
from app.runtime.enums import DebugMode

__all__ = [
    "CHAT_FILES",
    "CHAT_QUERY",
    "ResumeStateError",
    "StartPoint",
    "history_cutoff",
    "initial_pool",
    "plan_of",
    "start_point",
]

CHAT_QUERY = "query"
CHAT_FILES = "files"


class ResumeStateError(ValueError):
    """run.state 里调试方式要的东西缺了或者结构不对：建运行时就该存好，到这里说明被改坏了。"""


@dataclass(frozen=True, slots=True)
class StartPoint:
    plan: ExecutionPlan
    pool: VariablePool
    resume: Resume | None = None


def start_point(
    run: ClaimedRun,
    graph: Graph,
    sys_values: Mapping[str, Any],
    conversation: Mapping[str, Any],
) -> StartPoint:
    """抛 PlanError（图有环、试跑的节点不在图里）、NodeExecutionError（变量池超上限）、
    ResumeStateError。conversation 是调试会话里沿用的会话变量；from_node 不用它。"""
    if run.debug_mode == DebugMode.SINGLE_NODE:
        return _single_node(run, graph, sys_values, conversation)
    if run.debug_mode == DebugMode.FROM_NODE:
        return _from_node(run, graph, sys_values)
    plan = compile_plan(graph)
    return StartPoint(plan, initial_pool(plan, sys_values, conversation, run.inputs))


def plan_of(run: ClaimedRun, graph: Graph) -> ExecutionPlan:
    """暂停恢复用的执行计划，同开始时：单节点试跑只有选中的节点，其余是整张图。
    抛 PlanError、ResumeStateError。"""
    if run.debug_mode != DebugMode.SINGLE_NODE:
        return compile_plan(graph)
    if run.debug_node_id is None:
        raise ResumeStateError("单节点试跑缺少节点")
    return single_node_plan(graph, run.debug_node_id)


def history_cutoff(run: ClaimedRun) -> datetime | None:
    """从这里往下跑的历史截止时间；别的方式、或没存时为 None（取这次运行之前的）。"""
    if run.debug_mode != DebugMode.FROM_NODE:
        return None
    point = ResumePoint.from_state(run.resume)
    return None if point is None else point.history_before


# ---------------------------------------------------------------- 变量池的各部分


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


def _put_system(pool: VariablePool, sys_values: Mapping[str, Any]) -> None:
    for name, value in sys_values.items():
        pool.put(NS_SYS, name, value)


def _put_conversation(
    pool: VariablePool, plan: ExecutionPlan, conversation: Mapping[str, Any]
) -> None:
    for variable in plan.conversation:
        if variable.name:
            pool.put(NS_CONV, variable.name, _conversation_value(variable, conversation))


def _put_start(pool: VariablePool, plan: ExecutionPlan, inputs: Mapping[str, Any]) -> None:
    start = plan.nodes.get(START_NODE_ID)
    if start is not None:
        for name, value in _start_values(start, inputs).items():
            pool.put(NS_START, name, value)


def initial_pool(
    plan: ExecutionPlan,
    sys_values: Mapping[str, Any],
    conversation: Mapping[str, Any],
    inputs: Mapping[str, Any],
) -> VariablePool:
    pool = VariablePool()
    _put_system(pool, sys_values)
    _put_conversation(pool, plan, conversation)
    _put_start(pool, plan, inputs)
    return pool


# ---------------------------------------------------------------- 单节点试跑、从这里往下跑


def _single_node(
    run: ClaimedRun,
    graph: Graph,
    sys_values: Mapping[str, Any],
    conversation: Mapping[str, Any],
) -> StartPoint:
    if run.debug_node_id is None:
        raise ResumeStateError("单节点试跑缺少节点")
    plan = single_node_plan(graph, run.debug_node_id)
    given: dict[tuple[str, str], Any] = {}
    for dotted, value in run.node_inputs.items():
        namespace, _, name = dotted.partition(".")
        given[(namespace, name)] = value
    filled_conv = {
        name: value for (namespace, name), value in given.items() if namespace == NS_CONV
    }
    pool = VariablePool()
    _put_system(pool, sys_values)
    _put_conversation(pool, plan, {**conversation, **filled_conv})
    # 试的是容器时含内部节点从容器外取的变量
    for key in outer_refs(plan, run.debug_node_id):
        if key[0] not in (NS_SYS, NS_CONV):
            pool.put(key[0], key[1], given.get(key))
    return StartPoint(plan, pool)


def _from_node(run: ClaimedRun, graph: Graph, sys_values: Mapping[str, Any]) -> StartPoint:
    point = ResumePoint.from_state(run.resume)
    if point is None:
        raise ResumeStateError("从这里往下跑的起点不能解析")
    plan = compile_plan(graph)
    kept = {
        namespace: values
        for namespace, values in point.pool.items()
        if namespace not in (NS_SYS, NS_CONV)
    }
    pool = VariablePool.from_state(kept)
    _put_system(pool, sys_values)
    _put_conversation(pool, plan, point.pool.get(NS_CONV, {}))
    if START_NODE_ID not in point.resume.progress.settled:
        _put_start(pool, plan, run.inputs)
    return StartPoint(plan, pool, point.resume)
