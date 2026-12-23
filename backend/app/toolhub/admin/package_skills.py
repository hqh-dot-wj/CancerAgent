"""技能工具的说明和文件（docs/design/store-v1.md 7.7、12.2）。

SKILL.md 和文件列表在当前版本的行上，看某个文件的内容时才读制品。内容按纯文本给，最多 256 KiB，
超出的截断；二进制文件只给大小。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from app.toolhub.admin.context import AdminContext
from app.toolhub.admin.package_rows import skill_root
from app.toolhub.admin.package_storage import read_archive
from app.toolhub.admin.package_tools import require_current_version, require_package_tool
from app.toolhub.errors import tool_type_mismatch
from app.toolhub.package_errors import package_archive_unavailable, package_file_not_found
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.packages.rules import read_package_file
from app.toolhub.schemas.packages import SkillFileContentOut, SkillFileOut, ToolSkillOut

__all__ = ["TEXT_MAX_BYTES", "get_skill_file", "get_tool_skill"]

TEXT_MAX_BYTES = 256 * 1024


async def _skill_version(
    ctx: AdminContext, tool_id: str
) -> tuple[ToolPackageVersionTable, Mapping[str, Any]]:
    """当前版本和它的技能说明；函数包 409 TOOL_TYPE_MISMATCH。"""
    version = await require_current_version(ctx, await require_package_tool(ctx, tool_id))
    if version.skill is None:
        raise tool_type_mismatch("只有技能才有说明和文件")
    return version, version.skill


async def get_tool_skill(ctx: AdminContext, tool_id: str) -> ToolSkillOut:
    _, skill = await _skill_version(ctx, tool_id)
    return ToolSkillOut.model_validate(skill)


async def get_skill_file(ctx: AdminContext, tool_id: str, path: str) -> SkillFileContentOut:
    """path 要和文件列表里的一字不差，不做任何转换。"""
    version, skill = await _skill_version(ctx, tool_id)
    found = next((item for item in skill["files"] if item["path"] == path), None)
    if found is None:
        raise package_file_not_found()
    file = SkillFileOut.model_validate(found)
    if not file.is_text:
        return SkillFileContentOut(**file.model_dump(), text=None, truncated=False)
    archive = await read_archive(ctx, version)
    content = await asyncio.to_thread(read_package_file, archive, skill_root(skill["name"]) + path)
    if content is None:
        raise package_archive_unavailable()
    # 内容装的时候查过是 UTF-8；截断可能把最后一个字切成两半，丢掉那半个
    text = content[:TEXT_MAX_BYTES].decode("utf-8", errors="ignore")
    truncated = len(content) > TEXT_MAX_BYTES
    return SkillFileContentOut(**file.model_dump(), text=text, truncated=truncated)
