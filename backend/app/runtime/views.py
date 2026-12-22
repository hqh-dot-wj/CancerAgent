"""运行和步骤的行转成接口模型（docs/design/agent-v1.md 第 6.1、8 节），按库里的结果合成终态事件。

运行详情、调试运行列表、步骤列表和 SSE 共用这里的换算：用量、耗时、错误码、预览。
步骤的预览和截断标记用引擎的实现（engine/publisher.py、engine/steps.py）：和 node.end 事件一致；
变量池（第 17 节）的每个值也按同一种截法。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from app.agent.dsl import NS_CONV, NS_SYS, SYS_VARIABLES, NodeType, Snapshot, VarType
from app.agent.dsl.scope import graph_variables
from app.agent.enums import AgentKind
from app.runtime.engine.events import (
    PREVIEW_MAX_CHARS,
    EventModel,
    PendingItem,
    RunEndData,
    RunErrorData,
    RunEventName,
    RunUsage,
)
from app.runtime.engine.pause_state import PauseStateError, stored_pending
from app.runtime.engine.publisher import outputs_preview
from app.runtime.engine.publisher import preview as value_preview
from app.runtime.engine.runs import POOL_STATE_KEY
from app.runtime.engine.steps import TRUNCATED_TEXT_KEY, is_truncated
from app.runtime.enums import (
    RETRYABLE_RUN_ERRORS,
    TERMINAL_RUN_STATUSES,
    DebugMode,
    RunErrorCode,
    RunStatus,
    StepStatus,
)
from app.runtime.schemas import (
    DebugRunListItem,
    RunErrorOut,
    RunOut,
    RunStepDetailOut,
    RunStepOut,
    RunUsageOut,
    RunVariableOut,
    RunVariablesOut,
    StepErrorOut,
    StepTokensOut,
)
from app.runtime.tables import RunStepTable, RunTable

__all__ = [
    "TerminalEvent",
    "debug_run_item",
    "elapsed_ms",
    "io_preview",
    "run_error_code",
    "run_out",
    "step_detail_out",
    "step_out",
    "terminal_event",
    "variables_out",
]

MS_PER_SECOND = 1000
DEFAULT_ERROR_MESSAGE = "运行失败"
VarKey = tuple[str, str]
_USAGE_KEYS = ("input_tokens", "output_tokens", "cost_cny", "node_executions", "active_ms")


@dataclass(frozen=True, slots=True)
class TerminalEvent:
    """按库里的结果合成的 run.end 或 run.error；id 由结束时间算出，重连时不变。"""

    event_id: str
    name: RunEventName
    data: EventModel


# ---------------------------------------------------------------- 换算


def _ms_between(start: datetime | None, end: datetime | None) -> int | None:
    if start is None or end is None:
        return None
    return max(0, round((end - start).total_seconds() * MS_PER_SECOND))


def elapsed_ms(row: RunTable) -> int | None:
    """还没结束为 None；引擎记了 usage.active_ms（不含暂停）就用它，否则按开始到结束的时间。"""
    if row.ended_at is None:
        return None
    active = (row.usage or {}).get("active_ms")
    if isinstance(active, int) and not isinstance(active, bool) and active >= 0:
        return active
    return _ms_between(row.started_at or row.ended_at, row.ended_at) or 0


def _usage(raw: Mapping[str, Any] | None) -> RunUsageOut:
    """只取认识的键：引擎以后往 usage 里加别的东西，接口不跟着报错。"""
    known = {key: value for key, value in (raw or {}).items() if key in _USAGE_KEYS}
    try:
        return RunUsageOut.model_validate(known)
    except ValidationError:
        return RunUsageOut()


def run_error_code(raw: str | None, status: RunStatus) -> RunErrorCode:
    """库里的错误码不认识（以后的版本写的）时按 INTERNAL_ERROR；中断的没写码时是 INTERRUPTED。"""
    if raw is None:
        interrupted = status == RunStatus.INTERRUPTED
        return RunErrorCode.INTERRUPTED if interrupted else RunErrorCode.INTERNAL_ERROR
    try:
        return RunErrorCode(raw)
    except ValueError:
        return RunErrorCode.INTERNAL_ERROR


def _run_error(row: RunTable) -> RunErrorOut | None:
    status = RunStatus(row.status)
    if row.error_code is None and status not in {RunStatus.FAILED, RunStatus.INTERRUPTED}:
        return None
    return RunErrorOut(
        code=run_error_code(row.error_code, status),
        message=row.error_message or DEFAULT_ERROR_MESSAGE,
        node_id=row.error_node_id,
    )


def _pending(state: Mapping[str, Any] | None) -> list[PendingItem]:
    """run.state.pending 原样返回（第 5.3 节）；结构不对时不让整个详情接口失败。

    只给待处理项本身：恢复要的现场（state.paused，里面有节点的 resume_data）不经任何接口返回。
    """
    try:
        return stored_pending(state or {})
    except PauseStateError:
        return []


def _str_or_none(value: object) -> str | None:
    return None if value is None else str(value)


def io_preview(stored: Any) -> Any:
    """步骤 input、output 的预览，和 node.end 的 output_preview 同一种截法：按名字各自截断。

    超出上限的值引擎存的是截断的 JSON 文本，预览取这段文本。
    """
    if is_truncated(stored):
        return value_preview(stored.get(TRUNCATED_TEXT_KEY, ""))
    if isinstance(stored, dict):
        return outputs_preview(stored)
    return value_preview(stored)


# ---------------------------------------------------------------- 运行


def run_out(row: RunTable) -> RunOut:
    debug_mode = DebugMode(row.debug_mode) if row.debug_mode else None
    return RunOut(
        id=str(row.id),
        agent_id=str(row.agent_id),
        agent_version_id=_str_or_none(row.agent_version_id),
        kind=AgentKind(row.kind),
        debug=row.debug,
        debug_session_id=_str_or_none(row.debug_session_id),
        mode=debug_mode,
        node_id=row.debug_node_id,
        base_run_id=_str_or_none(row.base_run_id),
        status=RunStatus(row.status),
        created_by=row.created_by,
        inputs=dict(row.inputs or {}),
        answer=row.answer,
        outputs=row.outputs,
        usage=_usage(row.usage),
        error=_run_error(row),
        pending=_pending(row.state),
        created_at=row.created_at,
        started_at=row.started_at,
        ended_at=row.ended_at,
        elapsed_ms=elapsed_ms(row),
    )


def debug_run_item(row: RunTable) -> DebugRunListItem:
    """只用 repo.list_debug_runs 取出来的那几列。"""
    return DebugRunListItem(
        id=str(row.id),
        debug_session_id=str(row.debug_session_id),
        mode=DebugMode(row.debug_mode or DebugMode.FULL),
        node_id=row.debug_node_id,
        base_run_id=_str_or_none(row.base_run_id),
        status=RunStatus(row.status),
        created_at=row.created_at,
        elapsed_ms=elapsed_ms(row),
        usage=_usage(row.usage),
    )


# ---------------------------------------------------------------- 步骤


def _step_fields(row: RunStepTable) -> dict[str, Any]:
    usage = row.usage or {}
    error = (
        StepErrorOut(code=row.error_code, message=row.error_message or "")
        if row.error_code
        else None
    )
    return {
        "id": str(row.id),
        "node_id": row.node_id,
        "node_type": NodeType(row.node_type),
        "status": StepStatus(row.status),
        "attempt": row.attempt,
        "parent_step_id": _str_or_none(row.parent_step_id),
        "iteration_index": row.iteration_index,
        "started_at": row.started_at,
        "ended_at": row.ended_at,
        "elapsed_ms": _ms_between(row.started_at, row.ended_at),
        "tokens": StepTokensOut(
            input=int(usage.get("input_tokens") or 0), output=int(usage.get("output_tokens") or 0)
        ),
        "input_preview": io_preview(row.input),
        "output_preview": io_preview(row.output),
        "error": error,
    }


def step_out(row: RunStepTable) -> RunStepOut:
    return RunStepOut(**_step_fields(row))


def step_detail_out(row: RunStepTable) -> RunStepDetailOut:
    return RunStepDetailOut(
        **_step_fields(row),
        input=row.input,
        output=row.output,
        input_truncated=is_truncated(row.input),
        output_truncated=is_truncated(row.output),
        detail=row.detail,
    )


# ---------------------------------------------------------------- 终态事件（第 6.2 节）


def _terminal_id(row: RunTable) -> str:
    """Redis Stream 条目 ID 的格式（毫秒-序号）：客户端按 id 去重，重连拿到的是同一个。"""
    at = row.ended_at or row.created_at
    return f"{round(at.timestamp() * MS_PER_SECOND)}-0"


def _end_data(row: RunTable, status: RunStatus) -> RunEndData:
    usage = _usage(row.usage)
    return RunEndData(
        status="succeeded" if status == RunStatus.SUCCEEDED else "cancelled",
        answer=row.answer if row.kind == AgentKind.CHAT.value else None,
        outputs=row.outputs if row.kind == AgentKind.TASK.value else None,
        usage=RunUsage(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_cny=usage.cost_cny,
        ),
        elapsed_ms=elapsed_ms(row) or 0,
    )


def _error_data(row: RunTable, status: RunStatus) -> RunErrorData:
    code = run_error_code(row.error_code, status)
    return RunErrorData(
        status="interrupted" if status == RunStatus.INTERRUPTED else "failed",
        code=code,
        message=row.error_message or DEFAULT_ERROR_MESSAGE,
        retryable=code in RETRYABLE_RUN_ERRORS,
        node_id=row.error_node_id,
    )


def terminal_event(row: RunTable) -> TerminalEvent | None:
    """运行还没结束返回 None。"""
    status = RunStatus(row.status)
    if status not in TERMINAL_RUN_STATUSES:
        return None
    if status in {RunStatus.SUCCEEDED, RunStatus.CANCELLED}:
        return TerminalEvent(_terminal_id(row), RunEventName.RUN_END, _end_data(row, status))
    return TerminalEvent(_terminal_id(row), RunEventName.RUN_ERROR, _error_data(row, status))


# ---------------------------------------------------------------- 变量池（第 17 节）


def _stored_pool(state: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """run.state.pool；还没存下、或结构不对时为空。"""
    raw = (state or {}).get(POOL_STATE_KEY)
    if not isinstance(raw, dict):
        return {}
    return {namespace: values for namespace, values in raw.items() if isinstance(values, dict)}


def _declared_types(snapshot: Snapshot | None) -> dict[VarKey, VarType | None]:
    """声明过的变量和类型，按变量选择器的顺序：sys、conv、start，再按节点 id。

    快照不在了（正式运行的智能体被删）时只认得 sys。
    """
    if snapshot is None:
        return {(NS_SYS, name): var_type for name, var_type in SYS_VARIABLES.items()}
    variables = graph_variables(snapshot.graph, snapshot.kind)
    return {variable.key: variable.type for variable in variables}


def _variable_preview(value: Any) -> tuple[Any, bool]:
    """截法同步骤的 *_preview：字符串截字符数，对象、数组超长时换成截断的 JSON 文本。"""
    shown = value_preview(value)
    if isinstance(value, str):
        return shown, len(value) > PREVIEW_MAX_CHARS
    return shown, isinstance(value, dict | list) and isinstance(shown, str)


def _group(out: RunVariablesOut, namespace: str) -> list[RunVariableOut]:
    if namespace == NS_SYS:
        return out.sys
    if namespace == NS_CONV:
        return out.conv
    return out.nodes.setdefault(namespace, [])


def variables_out(row: RunTable, snapshot: Snapshot | None) -> RunVariablesOut:
    """run.state.pool 的预览。类型按这次运行的快照推导，推不出为 null；快照里没声明的排在最后。"""
    types = _declared_types(snapshot)
    rank = {key: index for index, key in enumerate(types)}
    entries = sorted(
        (
            (namespace, name, value)
            for namespace, values in _stored_pool(row.state).items()
            for name, value in values.items()
        ),
        key=lambda item: (rank.get((item[0], item[1]), len(rank)), item[0], item[1]),
    )
    out = RunVariablesOut(sys=[], conv=[], nodes={})
    for namespace, name, value in entries:
        shown, truncated = _variable_preview(value)
        variable_type = types.get((namespace, name))
        item = RunVariableOut(name=name, type=variable_type, value=shown, truncated=truncated)
        _group(out, namespace).append(item)
    return out
