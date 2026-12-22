"""调试运行（docs/design/agent-v1.md 第 17 节）：用草稿编译临时快照，建一条 debug=true 的运行。

顺序：调试方式 → 本人并发上限 → 编译临时快照（412、400 GRAPH_INVALID 由 agent 抛出）→ 输入校验
→ 落库。启动由调用方在提交之后做（ApiRuntime.launch）：运行还没提交，引擎读不到它。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import service as agent_service
from app.agent.enums import AgentKind
from app.core.config import Settings
from app.core.errors import AppError
from app.core.utils import uuid7
from app.iam.errors import bad_request
from app.runtime import repo
from app.runtime.enums import DebugMode, RunStatus
from app.runtime.errors import debug_run_limit
from app.runtime.inputs import validate_start_inputs
from app.runtime.schemas import DebugRunCreateIn
from app.runtime.tables import RunTable

__all__ = [
    "DEBUG_MODE_UNSUPPORTED",
    "SNAPSHOT_STATE_KEY",
    "DebugRunCreated",
    "create_debug_run",
    "debug_mode_unsupported",
]

DEBUG_MODE_UNSUPPORTED = "DEBUG_MODE_UNSUPPORTED"
# run.state 里只有这个键归接口层写，其余归引擎
SNAPSHOT_STATE_KEY = "snapshot"


@dataclass(frozen=True, slots=True)
class DebugRunCreated:
    run_id: uuid.UUID
    debug_session_id: uuid.UUID
    kind: AgentKind


def debug_mode_unsupported(mode: DebugMode) -> AppError:
    """单节点调试、从某节点重跑在 M2.2 做。"""
    return bad_request(
        DEBUG_MODE_UNSUPPORTED, "暂不支持这种调试方式", f"当前只支持完整运行，收到 {mode.value}"
    )


async def _session_id(
    session: AsyncSession, raw: str | None, *, user_id: str, agent_id: uuid.UUID
) -> uuid.UUID:
    """沿用传入的调试会话；不是合法 UUID、或里面有别人的运行时另起一个，返回值告诉前端实际用的。

    调试会话的多轮历史取同一会话里之前的运行，不能借别人的会话 id 读到别人的对话。
    """
    given = repo.parse_uuid(raw)
    if given is None:
        return uuid7()
    foreign = await repo.has_foreign_session_runs(
        session, given, user_id=user_id, agent_id=agent_id
    )
    return uuid7() if foreign else given


async def create_debug_run(
    session: AsyncSession,
    scope: agent_service.AccessScope,
    settings: Settings,
    *,
    agent_id: str,
    data: DebugRunCreateIn,
) -> DebugRunCreated:
    """只 flush，不提交。并发上限的计数和插入在同一个事务里，靠本人的咨询锁串行。"""
    if data.mode != DebugMode.FULL:
        raise debug_mode_unsupported(data.mode)
    user_id = scope.principal.user_id
    await repo.lock_debug_quota(session, user_id)
    limit = settings.runtime_debug_concurrency_per_user
    if await repo.count_active_debug_runs(session, user_id) >= limit:
        raise debug_run_limit(limit)
    compiled = await agent_service.compile_debug_snapshot(
        session, scope, agent_id=agent_id, draft_revision=data.draft_revision
    )
    snapshot = compiled.snapshot
    inputs = validate_start_inputs(snapshot, data.inputs)
    agent_uuid = uuid.UUID(compiled.agent_id)
    session_id = await _session_id(
        session, data.debug_session_id, user_id=user_id, agent_id=agent_uuid
    )
    row = await repo.add_run(
        session,
        RunTable(
            agent_id=agent_uuid,
            kind=snapshot.kind.value,
            debug=True,
            debug_session_id=session_id,
            created_by=user_id,
            status=RunStatus.QUEUED.value,
            inputs=inputs,
            state={SNAPSHOT_STATE_KEY: snapshot.model_dump(mode="json")},
            debug_mode=DebugMode.FULL.value,
        ),
    )
    return DebugRunCreated(row.id, session_id, AgentKind(snapshot.kind))
