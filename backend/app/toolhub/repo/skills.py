"""技能绑定的取数（docs/design/store-v1.md 10.2）：绑定、工具和现在装着的版本，以及工具的脚本。

技能整体绑定，没有 tool_binding_operation 行：脚本就是工具当前的全部操作。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.toolhub.enums import ToolType
from app.toolhub.execution.rows import canonical_agent_id
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.tables import InstalledToolTable, ToolBindingTable, ToolOperationTable

__all__ = [
    "BoundSkill",
    "SkillConfigRow",
    "load_bound_skills",
    "load_skill_configs",
    "load_tool_operations",
]

_B = ToolBindingTable
_T = InstalledToolTable
_V = ToolPackageVersionTable
_O = ToolOperationTable
# 工具的当前版本：按版本号找，被吊销以后状态不是 current
_CURRENT = and_(_V.tool_id == _T.id, _V.version == _T.package_version)


@dataclass(frozen=True, slots=True)
class BoundSkill:
    """version 是工具的当前版本。"""

    binding: ToolBindingTable
    tool: InstalledToolTable
    version: ToolPackageVersionTable

    @property
    def content(self) -> Mapping[str, Any]:
        """SKILL.md 的内容和技能目录的文件（package_tables.py 的 skill）。"""
        if self.version.skill is None:
            raise ValueError(f"版本 {self.version.id} 没有技能的内容")
        return self.version.skill


@dataclass(frozen=True, slots=True)
class SkillConfigRow:
    """一个技能绑定的配置：密钥在绑定或工具上，有哪些密钥项看清单。"""

    binding: ToolBindingTable
    tool: InstalledToolTable
    manifest: Mapping[str, Any]


async def load_bound_skills(
    session: AsyncSession, agent_id: str, binding_ids: Sequence[str]
) -> list[BoundSkill]:
    """只取属于 agent_id、指向技能的绑定。"""
    agent = canonical_agent_id(agent_id)
    if agent is None or not binding_ids:
        return []
    stmt = (
        select(_B, _T, _V)
        .join(_T, _T.id == _B.tool_id)
        .join(_V, _CURRENT)
        .where(_B.id.in_(list(binding_ids)), _B.agent_id == agent, _T.type == ToolType.SKILL.value)
    )
    rows = (await session.execute(stmt)).all()
    return [BoundSkill(binding, tool, version) for binding, tool, version in rows]


async def load_skill_configs(session: AsyncSession, agent_id: str) -> list[SkillConfigRow]:
    """agent_id 绑的全部技能，不管停没停用。"""
    agent = canonical_agent_id(agent_id)
    if agent is None:
        return []
    stmt = (
        select(_B, _T, _V.manifest)
        .join(_T, _T.id == _B.tool_id)
        .join(_V, _CURRENT)
        .where(_B.agent_id == agent, _T.type == ToolType.SKILL.value)
    )
    rows = (await session.execute(stmt)).all()
    return [SkillConfigRow(binding, tool, manifest) for binding, tool, manifest in rows]


async def load_tool_operations(
    session: AsyncSession, tool_ids: Collection[str]
) -> dict[str, list[ToolOperationTable]]:
    """工具 ID → 它的全部操作，按清单里的顺序。"""
    if not tool_ids:
        return {}
    stmt = select(_O).where(_O.tool_id.in_(list(tool_ids))).order_by(_O.tool_id, _O.position)
    rows = (await session.execute(stmt)).scalars().all()
    found: dict[str, list[ToolOperationTable]] = {}
    for row in rows:
        found.setdefault(row.tool_id, []).append(row)
    return found
