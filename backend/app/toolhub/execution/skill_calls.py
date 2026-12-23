"""技能的说明、文件和工作区（docs/design/store-v1.md 第 10 节），ToolhubServiceImpl 的技能部分。
脚本的调用不在这里：走 calls.CallRunner，到「调用」一步分派到 skill_scripts.py。

- 激活、读文件先查绑定和工具能不能用（停用、吊销、缺配置），错误码同调用（availability.py）；
  不限流，不计熔断和指标，不写 last_call_error；
- 说明、技能目录里的文件读平台存着的当前版本，是管理员装的，不用脱敏；工作区里的文件是脚本写的，
  交给模型之前要脱敏（skill_base.py）；
- 导入、导出在 skills/transfer.py，工作区的读写在 skills/sessions.py。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

from app.toolhub.enums import CallErrorCode, ToolhubIssueCode
from app.toolhub.execution.availability import CALL_ERRORS, CALL_MESSAGES, binding_issue
from app.toolhub.execution.call_effects import Stop, failure_result
from app.toolhub.execution.package_reading import missing_version
from app.toolhub.execution.rows import BoundTool
from app.toolhub.execution.skill_base import SkillBase, stop_of
from app.toolhub.executor.redact import Redactor
from app.toolhub.packages.rules import read_package_file
from app.toolhub.repo.skills import BoundSkill, load_bound_skills, load_tool_operations
from app.toolhub.service import (
    SkillDescriptor,
    SkillExport,
    SkillImport,
    SkillInputFile,
    ToolCallContext,
    ToolCallResult,
)
from app.toolhub.skills.describing import describe_skill
from app.toolhub.skills.errors import SkillArgumentsError, SkillError
from app.toolhub.skills.paths import WORKSPACE_ROOT
from app.toolhub.skills.reading import (
    FileView,
    archive_path,
    file_view,
    skill_file_problem,
    workspace_file_path,
)
from app.toolhub.skills.results import clip_text
from app.toolhub.skills.snapshot import read_files
from app.toolhub.skills.transfer import SkillTransfer

__all__ = ["SkillCalls"]

_MS_PER_SECOND = 1000
_NO_SECRETS = Redactor(())


def _unusable(issue: ToolhubIssueCode) -> Stop:
    code = CALL_ERRORS.get(issue, CallErrorCode.REPUBLISH_REQUIRED)
    return Stop(code, CALL_MESSAGES.get(issue, ""))


class SkillCalls:
    def __init__(self, skill: SkillBase) -> None:
        self._skill = skill
        self._base = skill.execution
        self._transfer = SkillTransfer(skill.sessions, skill.objects)

    async def describe(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, SkillDescriptor]:
        async with self._base.reader.read() as (session, _):
            skills = await load_bound_skills(session, agent_id, binding_ids)
            tool_ids = {skill.tool.id for skill in skills}
            operations = await load_tool_operations(session, tool_ids)
        found = (describe_skill(item, operations.get(item.tool.id, ())) for item in skills)
        return {item.binding_id: item for item in found if item is not None}

    # ------------------------------------------------------------ 激活、读文件

    async def _bound(self, binding_id: str, ctx: ToolCallContext) -> BoundSkill | Stop:
        async with self._base.reader.read() as (session, _):
            found = await load_bound_skills(session, ctx.agent_id, [binding_id])
        if not found:
            return _unusable(ToolhubIssueCode.TOOL_BINDING_NOT_FOUND)
        issue = binding_issue(BoundTool(found[0].binding, found[0].tool))
        return found[0] if issue is None else _unusable(issue)

    def _answer(
        self, started: float, view: FileView | Stop, data: Mapping[str, Any] | None = None
    ) -> ToolCallResult:
        elapsed_ms = max(0, int((self._base.clock() - started) * _MS_PER_SECOND))
        if isinstance(view, Stop):
            return failure_result(view.code, view.message, elapsed_ms, timeout=view.timeout)
        text, cut = clip_text(view.text, self._base.settings.toolhub_result_max_text_chars)
        return ToolCallResult(
            status="succeeded",
            text=text,
            data=data,
            error_code=None,
            error_message=None,
            elapsed_ms=elapsed_ms,
            truncated=view.truncated or cut,
        )

    async def activate(self, binding_id: str, ctx: ToolCallContext) -> ToolCallResult:
        started = self._base.clock()
        skill = await self._bound(binding_id, ctx)
        if isinstance(skill, Stop):
            return self._answer(started, skill)
        body = FileView(skill.content["body"], truncated=False)
        files = [item["path"] for item in skill.content["files"]]
        return self._answer(started, body, {"files": files})

    async def read_file(self, binding_id: str, path: str, ctx: ToolCallContext) -> ToolCallResult:
        started = self._base.clock()
        skill = await self._bound(binding_id, ctx)
        if isinstance(skill, Stop):
            return self._answer(started, skill)
        try:
            view = await self._view(skill, path, ctx)
        except SkillError as exc:
            view = stop_of(exc)
        return self._answer(started, view)

    async def _view(self, skill: BoundSkill, path: str, ctx: ToolCallContext) -> FileView | Stop:
        inside = workspace_file_path(path)
        if inside is not None:
            return await self._workspace_file(inside, ctx)
        return await self._skill_file(skill, path, ctx)

    async def _skill_file(
        self, skill: BoundSkill, path: str, ctx: ToolCallContext
    ) -> FileView | Stop:
        problem = skill_file_problem(path, skill.content)
        if problem is not None:
            raise SkillArgumentsError(problem)
        version = skill.version
        archive = await self._skill.packages.archive(
            version.object_key, version.sha256, deadline=ctx.deadline
        )
        if isinstance(archive, Stop):
            return archive
        name = archive_path(skill.content["name"], path)
        content = await asyncio.to_thread(read_package_file, archive, name)
        if content is None:  # 库里的文件列表就是照这个制品记的
            return missing_version(skill.tool)
        return file_view(path, content, _NO_SECRETS)

    async def _workspace_file(self, path: str, ctx: ToolCallContext) -> FileView:
        sessions = self._skill.sessions
        async with sessions.within_deadline(ctx):
            data = await sessions.read(await sessions.latest(ctx))
            found = await asyncio.to_thread(read_files, data, path.__eq__)
        if path not in found:
            shown = f"{WORKSPACE_ROOT}/{path}"
            raise SkillArgumentsError(f"工作区里没有文件 {shown!r}")
        redactor = await self._skill.redactor(ctx.agent_id)
        return await asyncio.to_thread(file_view, path, found[path], redactor)

    # ------------------------------------------------------------ 工作区

    async def import_files(
        self, files: Sequence[SkillInputFile], ctx: ToolCallContext
    ) -> SkillImport:
        try:
            paths = await self._transfer.bring_in(files, ctx)
        except SkillError as exc:
            stop = stop_of(exc)
            return SkillImport("failed", (), stop.code.value, stop.message)
        return SkillImport("succeeded", paths)

    async def export_files(self, ctx: ToolCallContext) -> SkillExport:
        redactor = await self._skill.redactor(ctx.agent_id)
        try:
            files, skipped = await self._transfer.take_out(ctx, redactor)
        except SkillError as exc:
            stop = stop_of(exc)
            return SkillExport("failed", (), 0, stop.code.value, stop.message)
        return SkillExport("succeeded", files, skipped)

    async def release(self, run_id: str) -> None:
        await self._skill.sessions.release(run_id)
