"""运行用的快照（docs/design/agent-v1.md 第 11.3、17 节）。

调试运行的临时快照在 run.state.snapshot，正式运行的在它的版本里（经 agent.service 取）。
graph 都先经 dsl/migrate.py 升到当前版本。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import service as agent_service
from app.agent.dsl import Snapshot, migrate_graph
from app.core.errors import AppError
from app.runtime.engine.runs import SNAPSHOT_STATE_KEY
from app.runtime.tables import RunTable

__all__ = ["parse_debug_snapshot", "run_snapshot"]


def parse_debug_snapshot(raw: Any) -> Snapshot | None:
    """run.state.snapshot；缺了或者不能解析（含 dsl_version 不认识）时返回 None。"""
    if not isinstance(raw, Mapping):
        return None
    try:
        return Snapshot.model_validate({**raw, "graph": migrate_graph(raw["graph"])})
    except (KeyError, TypeError, ValueError):
        return None


async def run_snapshot(session: AsyncSession, row: RunTable) -> Snapshot | None:
    """这次运行用的快照；正式运行的智能体或版本已经不在时返回 None。"""
    if row.debug:
        return parse_debug_snapshot((row.state or {}).get(SNAPSHOT_STATE_KEY))
    if row.agent_version_id is None:
        return None
    try:
        compiled = await agent_service.load_published_snapshot(
            session, str(row.agent_id), version_id=str(row.agent_version_id)
        )
    except AppError:
        return None
    return compiled.snapshot
