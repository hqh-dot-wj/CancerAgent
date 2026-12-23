"""技能绑定 → SkillDescriptor（docs/design/store-v1.md 10.2、10.3）。纯函数。

名字、描述取当前版本的 SKILL.md，脚本的路径取清单，说明和参数取复核过的操作定义；字段的写法和
describe_bindings 一样，用同一个 descriptor。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.toolhub.execution.bindings_view import descriptor
from app.toolhub.execution.rows import BoundOperation, BoundTool
from app.toolhub.repo.skills import BoundSkill
from app.toolhub.service import SkillDescriptor, SkillScript
from app.toolhub.skills.names import RUN_SKILL_SCRIPT
from app.toolhub.tables import ToolOperationTable

__all__ = ["describe_skill", "script_operation", "script_paths"]


def script_paths(manifest: Mapping[str, Any]) -> dict[str, str]:
    """脚本名 → 技能目录下的相对路径。"""
    return {item["name"]: item["path"] for item in manifest["skill"].get("scripts", [])}


def script_operation(binding_id: str, row: ToolOperationTable) -> BoundOperation:
    """技能的绑定没有 tool_binding_operation 行：现造一行，函数名一律是 run_skill_script。"""
    return BoundOperation(
        binding_id=binding_id, operation=row.name, function_name=RUN_SKILL_SCRIPT, definition=row
    )


def describe_skill(
    skill: BoundSkill, operations: Sequence[ToolOperationTable]
) -> SkillDescriptor | None:
    """当前版本没有 SKILL.md 的内容时为 None：技能包一定有，这里只为收窄类型。"""
    content = skill.version.skill
    if content is None:
        return None
    paths = script_paths(skill.version.manifest)
    bound = BoundTool(skill.binding, skill.tool)
    scripts: list[SkillScript] = []
    for row in operations:
        item = descriptor(bound, script_operation(skill.binding.id, row))
        if item is not None and row.name in paths:
            scripts.append(SkillScript(path=paths[row.name], descriptor=item))
    return SkillDescriptor(
        binding_id=skill.binding.id,
        name=content["name"],
        description=content["description"],
        package_id=skill.version.package_id,
        version=skill.version.version,
        tool_name=skill.tool.name,
        scripts=tuple(scripts),
    )
