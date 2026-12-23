"""技能节点的执行器（docs/design/store-v1.md 第 11 节）：让模型按一个技能的说明完成任务。

- 循环用 agent-loop/2 的 ModelLoop（harness/agent_loop_v2.py），和智能体节点同一套：上限、确认和
  暂停、节点什么时候失败、产出文件都一样。
- 技能一开始就是激活的：说明、文件列表和脚本放进系统提示词，不再给 activate_skill。这一次读说明
  不是模型调的，不计次数、不发事件、不进详情。
- 输入文件：files 引用的文件值经 NodeContext 查出对象，开始时写进工作区的 inputs/，只写一次；
  暂停后恢复，工作区还在，不再写。用户消息是渲染后的 instruction，后面附它们的路径、类型和大小。
  模型照着清单里的路径读文件，所以路径和工作区里的一字不差：文件名里显示不了的字符，写进去以前
  就换掉，不在清单里转义。
- output_schema：循环结束以后再调一次模型，不带工具、不流式，把结果按字段声明整理成一个对象，
  放进 data，不符合声明的按 OUTPUT_INVALID 失败。这次调用计入用量，不计入步数。
  先整理、再取产出的文件：整理失败时不留下没人用的文件。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from app.agent.dsl import FieldDecl, SkillConfig
from app.model_hub.domain import (
    CanonicalMessage,
    ContentPart,
    TextPart,
    ToolCallPart,
    ToolResultPart,
)
from app.runtime.engine.context import (
    TOOL_NODE_CALL_ID,
    InputFile,
    NodeContext,
    NodeExecutionError,
    NodeOutcome,
    PlannedNode,
    ResumeInput,
)
from app.runtime.engine.events import ToolConfirmationItem
from app.runtime.harness.agent_loop_v2 import LoopSettings, ModelLoop, guarded
from app.runtime.harness.calls import call_model, chat_request, node_config
from app.runtime.harness.prompting import Prompt, assemble, skill_content_block
from app.runtime.harness.skills import SkillTable, activate, load_skills
from app.runtime.harness.structured import (
    fields_schema,
    json_format,
    parse_json_object,
    validate_fields,
)
from app.runtime.tool_calls import toolhub_error
from app.toolhub.service import SkillInputFile

__all__ = ["SkillExecutor"]

SYSTEM_PROMPT = "你要用下面这个技能完成用户交给你的任务。按技能说明里的步骤做，做完以后说明结果。"
INPUT_FILES_TITLE = "输入文件已经放进工作区："
WORKSPACE_ROOT = "/workspace"
IMPORT_FAILED_MESSAGE = "没能把输入文件放进工作区"
SCHEMA_NAME = "skill_output"
STRUCTURED_PROMPT = "任务已经完成。把结果整理成要求的 JSON 对象，只用上面出现过的信息。"
# 步骤详情里标出这一次调用不是循环里的
STRUCTURED_PURPOSE = "output_schema"
UNIT = 1024
# 控制字符、行和段的分隔符会把清单的一行断开，< 能拼出标记
_UNSHOWABLE = re.compile(r"[<\x00-\x1f\x7f-\x9f\u2028\u2029]")
NAME_SUBSTITUTE = "_"


def _shown_size(size: int) -> str:
    if size < UNIT:
        return f"{size} B"
    value = size / UNIT
    return f"{value:.1f} KB" if value < UNIT else f"{value / UNIT:.1f} MB"


def _source(file: InputFile) -> SkillInputFile:
    """要写进工作区的文件。名字来自上游脚本的产出，不可信。"""
    return replace(file.source, name=_UNSHOWABLE.sub(NAME_SUBSTITUTE, file.source.name))


def _file_line(path: str, file: InputFile) -> str:
    return f"- {WORKSPACE_ROOT}/{path}（{file.mime_type}，{_shown_size(file.source.size)}）"


def _plain_text(part: ContentPart) -> str:
    if isinstance(part, TextPart):
        return part.text
    if isinstance(part, ToolCallPart):
        return f"（调用 {part.name}：{part.arguments_json}）"
    return part.content if isinstance(part, ToolResultPart) else ""


def _plain_messages(messages: Sequence[CanonicalMessage]) -> list[CanonicalMessage]:
    """工具调用和结果换成文字：请求不带工具时，有的上游不收含工具调用的消息。

    工具结果改成用户消息，标记原样保留；思考不带。
    """
    plain: list[CanonicalMessage] = []
    for message in messages:
        text = "\n".join(filter(None, (_plain_text(part) for part in message.parts)))
        if text:
            role = "user" if message.role == "tool" else message.role
            plain.append(replace(message, role=role, parts=(TextPart(text),)))
    return plain


@dataclass(frozen=True, slots=True)
class _SkillRun:
    loop: ModelLoop
    config: SkillConfig

    async def execute(self) -> NodeOutcome:
        loop = self.loop
        loop.skills = await self._skills()
        values = self._file_values()
        files = await loop.ctx.load_input_files(values) if values else ()
        system = await self._system_prompt()
        paths = await self._import(files)
        query = "\n\n".join(filter(None, (loop.ctx.render(self.config.instruction), paths)))
        loop.state.messages = list(assemble(Prompt(query=query, system=system)).messages)
        return await self._finish(await loop.run())

    async def resume(self, resumed: ResumeInput) -> NodeOutcome:
        """技能按现在的定义重新取；说明已经在消息里，输入文件已经在工作区里。"""
        loop = self.loop
        loop.restore(resumed.data)
        loop.skills = await self._skills()
        await loop.settle(resumed.resolutions)
        return await self._finish(await loop.run())

    async def _skills(self) -> SkillTable:
        return await load_skills(self.loop.ctx, [self.config.skill_binding_id], activatable=False)

    async def _system_prompt(self) -> str:
        (skill,) = self.loop.skills.skills.values()
        outcome = await activate(self.loop.ctx, skill, TOOL_NODE_CALL_ID)
        if outcome.error is not None:
            raise NodeExecutionError(outcome.error.code, outcome.error.message)
        return f"{SYSTEM_PROMPT}\n\n{skill_content_block(skill.source, outcome.content)}"

    def _file_values(self) -> list[Any]:
        """files 引用的值：一个文件，文件的数组，或者 null（来源被跳过）。"""
        ref = self.config.files
        value = None if ref is None else self.loop.ctx.resolve(ref)
        if value is None:
            return []
        return list(value) if isinstance(value, list | tuple) else [value]

    async def _import(self, files: Sequence[InputFile]) -> str:
        """写进工作区，返回附在用户消息后面的清单；没有输入文件时是空串。"""
        if not files:
            return ""
        ctx = self.loop.ctx
        ctx.check_cancelled()
        imported = await ctx.toolhub.import_skill_files(
            [_source(file) for file in files], ctx.tool_call(TOOL_NODE_CALL_ID)
        )
        if imported.status != "succeeded":
            message = imported.error_message or IMPORT_FAILED_MESSAGE
            error = toolhub_error(imported.error_code, message)
            raise NodeExecutionError(error.code, error.message)
        pairs = zip(imported.paths, files, strict=True)
        return "\n".join((INPUT_FILES_TITLE, *(_file_line(path, file) for path, file in pairs)))

    async def _finish(self, pending: tuple[ToolConfirmationItem, ...]) -> NodeOutcome:
        loop, schema = self.loop, self.config.output_schema
        if pending:
            return loop.paused(pending)
        outputs: dict[str, Any] = {"text": loop.text}
        if schema is not None:
            outputs["data"] = await self._structured(schema.fields)
        outputs["files"] = await loop.export_files()
        return loop.succeeded(outputs)

    async def _structured(self, fields: Sequence[FieldDecl]) -> dict[str, Any]:
        loop, limits = self.loop, self.config.limits
        prompt = CanonicalMessage.user(STRUCTURED_PROMPT)
        request = chat_request(
            loop.ctx,
            self.config.model,
            [*_plain_messages(loop.state.messages), prompt],
            max_output_tokens=limits.max_output_tokens,
            response_format=json_format(fields_schema(fields), SCHEMA_NAME),
        )
        reply = await call_model(loop.ctx, request, loop.state.log, stream=False)
        loop.state.log.annotate(purpose=STRUCTURED_PURPOSE)
        return validate_fields(parse_json_object(reply.text), fields)


class SkillExecutor:
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        run = _skill_run(node, ctx)
        return await guarded(run.loop, run.execute())

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resumed: ResumeInput
    ) -> NodeOutcome:
        """接着暂停前的循环往下跑，可以再次暂停。"""
        run = _skill_run(node, ctx)
        return await guarded(run.loop, run.resume(resumed))


def _skill_run(node: PlannedNode, ctx: NodeContext) -> _SkillRun:
    config = node_config(node, SkillConfig)
    settings = LoopSettings(config.model, config.limits)
    return _SkillRun(ModelLoop(node, ctx, settings), config)
