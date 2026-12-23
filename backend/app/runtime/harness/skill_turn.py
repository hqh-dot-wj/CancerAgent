"""一轮回复里的技能调用（docs/design/store-v1.md 10.2–10.4）：在 ToolTurn 上接三个函数。

- 参数先在这里查：解析时就看出问题的（arguments.py）、不合函数的参数结构、没有这个脚本、
  {args, files} 不合脚本自己的输入结构、files 的路径越界或者内容太大，都按 TOOL_ARGUMENTS_INVALID
  交回模型，不调 toolhub，也不请用户确认。
- 跑脚本就是调技能绑定的一个操作，和工具的操作走同一条路（tools.py）：确认、暂停、恢复、拒绝
  都一样。激活、读文件不用确认；失败同样按 AGENT_FATAL_ERRORS 决定要不要让节点失败。
- 交回模型的：技能说明、技能目录里的文件用 <skill_content>；脚本的输出、工作区里的文件是数据，
  用 <tool_result>。
- 事件和详情里，写进工作区的文件只留名字，不留内容：参数解析得出来的，不合法也按解析后的显示。
- 详情里的每一项多一个 skill（见 _detail）：键总是齐的，用不上的是 null。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from app.model_hub.domain import CanonicalMessage, ToolCallPart
from app.runtime.engine.context import NodeContext
from app.runtime.engine.events import SkillCallData
from app.runtime.engine.publisher import cut_utf8
from app.runtime.harness.arguments import parse_arguments
from app.runtime.harness.calls import CallLog
from app.runtime.harness.prompting import skill_content_block, skill_content_message
from app.runtime.harness.skills import (
    PATH_PARAM,
    SCRIPT_INPUTS,
    SCRIPT_PARAM,
    SKILL_PARAM,
    BoundSkill,
    SkillMemory,
    SkillTable,
    activate,
    find_script,
)
from app.runtime.harness.tools import (
    DeferredCall,
    FunctionTable,
    ToolTurn,
    result_message,
)
from app.runtime.json_values import storable
from app.runtime.tool_calls import (
    CallOutcome,
    Invocation,
    ToolTarget,
    announce,
    outcome_of,
    report,
)
from app.toolhub.service import (
    ACTIVATE_SKILL,
    READ_SKILL_FILE,
    RUN_SKILL_SCRIPT,
    SkillScript,
    script_problem,
    validate_arguments,
)

__all__ = ["SkillTurn"]

SkillAction = Literal["activate", "read", "run"]

# 技能目录里的文件都是相对路径；以 / 开头的是工作区里的
ABSOLUTE_PREFIX = "/"
# 事件、详情里显示的技能名、路径、脚本名：模型给的不一定对，长的截断
SHOWN_NAME_MAX_CHARS = 1024
# 详情里各留多少：stdout、stderr 各 4 KiB，args 合计 4 KiB，变化同交给模型的那份最多 50 项
DETAIL_TEXT_MAX_BYTES = 4 * 1024
DETAIL_ARGS_MAX = 64
DETAIL_FILES_MAX = 10
DETAIL_CHANGES_MAX = 50

UNKNOWN_SKILL_MESSAGE = "没有这个技能"

_ACTIONS: Mapping[str, SkillAction] = MappingProxyType(
    {ACTIVATE_SKILL: "activate", READ_SKILL_FILE: "read", RUN_SKILL_SCRIPT: "run"}
)


# ---------------------------------------------------------------- 详情


def _shown(value: object) -> str | None:
    return storable(value[:SHOWN_NAME_MAX_CHARS]) if isinstance(value, str) else None


def _shown_args(raw: object) -> tuple[list[str] | None, bool | None]:
    """（合计留前 4 KiB 的参数，截没截）；没给、给的不合要求时都是 null。"""
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        return None, None
    given = [storable(item) for item in raw]
    kept: list[str] = []
    left = DETAIL_TEXT_MAX_BYTES
    for item in given[:DETAIL_ARGS_MAX]:
        shown = cut_utf8(item, left)
        kept.append(shown)
        left -= len(shown.encode("utf-8"))
        if left <= 0:
            break
    return kept, kept != given


def _shown_files(raw: object) -> list[str] | None:
    """只记文件名，内容不进详情。"""
    if not isinstance(raw, Mapping):
        return None
    names = list(raw)[:DETAIL_FILES_MAX]
    return [storable(str(name)[:SHOWN_NAME_MAX_CHARS]) for name in names]


def _stream(data: Mapping[str, Any], name: str) -> tuple[str | None, bool | None]:
    """stdout、stderr 各留前 4 KiB；没有跑起来的是 null。"""
    text = data.get(name)
    if not isinstance(text, str):
        return None, None
    kept = cut_utf8(text, DETAIL_TEXT_MAX_BYTES)
    return kept, bool(data.get(f"{name}_truncated")) or kept != text


def _changes(data: Mapping[str, Any]) -> tuple[list[Any] | None, bool | None]:
    changes = data.get("changes")
    if changes is None:
        return None, None
    kept = list(changes)[:DETAIL_CHANGES_MAX]
    return kept, bool(data.get("changes_truncated")) or len(kept) < len(changes)


def _detail(skill: SkillCallData, call: Invocation, outcome: CallOutcome | None) -> dict[str, Any]:
    """详情里的 skill：action、name、path、script，跑脚本的参数和结果。"""
    running = skill.action == "run"
    result = outcome.result if running and outcome is not None else None
    data: Mapping[str, Any] = (result.data if result is not None else None) or {}
    args, args_truncated = _shown_args(call.arguments.get("args") if running else None)
    stdout, stdout_truncated = _stream(data, "stdout")
    stderr, stderr_truncated = _stream(data, "stderr")
    changes, changes_truncated = _changes(data)
    return {
        **skill.model_dump(mode="json"),
        "args": args,
        "args_truncated": args_truncated,
        "files": _shown_files(call.arguments.get("files")) if running else None,
        "exit_code": data.get("exit_code"),
        "stdout": stdout,
        "stderr": stderr,
        "stdout_truncated": stdout_truncated,
        "stderr_truncated": stderr_truncated,
        "changes": changes,
        "changes_truncated": changes_truncated,
    }


# ---------------------------------------------------------------- 一轮里的调用


@dataclass(frozen=True, slots=True)
class _Request:
    """模型的一次技能调用：认出来的技能和脚本，和第一个不对的地方。"""

    call: Invocation
    problem: str | None
    skill: BoundSkill | None
    script: SkillScript | None


@dataclass(frozen=True, slots=True)
class _Consulted:
    """激活、读文件的结果。block 是加好标记的技能内容；为 None 时按工具结果交回。"""

    outcome: CallOutcome
    block: str | None = None


def _script_arguments(given: Mapping[str, Any]) -> dict[str, Any]:
    """交给 call_operation 的参数：模型给的 args、files 原样，没给的不补。"""
    return {name: given[name] for name in SCRIPT_INPUTS if name in given}


def _script_problem(
    skill: BoundSkill, script: SkillScript | None, given: Mapping[str, Any]
) -> str | None:
    if script is None:
        names = "、".join(item.descriptor.operation for item in skill.descriptor.scripts)
        return f"技能 {skill.name} 没有这个脚本，可以运行的有：{names}"
    arguments = _script_arguments(given)
    return validate_arguments(script.descriptor.input_schema, arguments) or script_problem(
        arguments
    )


def _read_request(part: ToolCallPart, skills: SkillTable, call_id: str) -> _Request:
    """认技能、找脚本、查参数。名字认不出来的照样记下模型给的，事件和详情里看得到。"""
    action = _ACTIONS[part.name]
    parsed = parse_arguments(part.arguments_json)
    # 值为 null 的参数当作没给
    given = {name: value for name, value in parsed.values.items() if value is not None}
    schema = skills.functions[part.name].input_schema
    problem = parsed.problem or validate_arguments(schema, given)
    skill, script = skills.find(given.get(SKILL_PARAM)), None
    if skill is not None and action == "run":
        script = skill.script(given.get(SCRIPT_PARAM))
        problem = problem or _script_problem(skill, script, given)
    operation = "" if script is None else script.descriptor.operation
    call = Invocation(
        call_id=call_id,
        binding_id="" if skill is None else skill.binding_id,
        operation=operation,
        arguments=_script_arguments(given) if script is not None and problem is None else given,
        function_name=part.name,
        # 只有不是 JSON 对象的才给原文：解析得出来的按解析后的显示，files 不带内容
        raw_arguments=parsed.raw if parsed.problem is not None and not parsed.values else None,
        problem=problem,
        skill=SkillCallData(
            action=action,
            name=_shown(given.get(SKILL_PARAM)) or "",
            path=_shown(given.get(PATH_PARAM)) if action == "read" else None,
            script=(operation or _shown(given.get(SCRIPT_PARAM))) if action == "run" else None,
        ),
    )
    return _Request(call, problem, skill, script)


class SkillTurn(ToolTurn):
    """一轮回复里的调用：技能的三个函数在这里处理，其余照旧。memory 是这次节点执行共用的。"""

    def __init__(
        self,
        ctx: NodeContext,
        node_id: str,
        table: FunctionTable,
        records: list[dict[str, Any]],
        *,
        log: CallLog,
        skills: SkillTable,
        memory: SkillMemory,
    ) -> None:
        super().__init__(ctx, node_id, table, records, log=log)
        self._skills = skills
        self._memory = memory

    async def _handle(self, part: ToolCallPart) -> CanonicalMessage | DeferredCall:
        if part.name not in self._skills.functions:
            return await super()._handle(part)
        request = _read_request(part, self._skills, self._unique(part.id))
        call, skill = request.call, request.skill
        if skill is None or request.problem is not None:
            return await self._refuse(part, call, request.problem or UNKNOWN_SKILL_MESSAGE)
        if request.script is not None:
            target = skill.target(request.script)
            return await self._call_operation(DeferredCall(part, call, target))
        return await self._consult(part, call, skill)

    async def _consult(
        self, part: ToolCallPart, call: Invocation, skill: BoundSkill
    ) -> CanonicalMessage:
        """激活、读文件：读的是平台存着的技能包或者工作区，不用确认。"""
        await announce(self._ctx, self._node_id, call)
        if part.name == ACTIVATE_SKILL:
            consulted = await self._activate(call, skill)
        else:
            consulted = await self._read_file(call, skill)
        outcome = consulted.outcome
        await report(self._ctx, self._node_id, call, outcome)
        self._records.append(self._record(call, outcome))
        self._stop_if_fatal(outcome)
        if consulted.block is None:
            return result_message(part.id, part.name, outcome)
        return skill_content_message(part.id, part.name, consulted.block)

    async def _activate(self, call: Invocation, skill: BoundSkill) -> _Consulted:
        """同一个版本再次激活只回一句话：说明已经在前面的消息里，不再调 toolhub。"""
        if self._memory.is_active(skill):
            message = f"技能 {skill.name} 已经激活，说明在前面的结果里"
            return _Consulted(CallOutcome("succeeded", message))
        outcome = await activate(self._ctx, skill, call.call_id)
        if outcome.status != "succeeded":
            return _Consulted(outcome)
        self._memory.activate(skill)
        return _Consulted(outcome, skill_content_block(skill.source, outcome.content))

    async def _read_file(self, call: Invocation, skill: BoundSkill) -> _Consulted:
        self._ctx.check_cancelled()
        path = str(call.arguments[PATH_PARAM])
        result = await self._ctx.toolhub.read_skill_file(
            skill.binding_id, path, self._ctx.tool_call(call.call_id)
        )
        outcome = outcome_of(result)
        if outcome.status != "succeeded" or path.startswith(ABSOLUTE_PREFIX):
            return _Consulted(outcome)
        return _Consulted(outcome, skill_content_block(skill.source, outcome.content, path=path))

    async def _find_target(self, call: Invocation) -> ToolTarget:
        if call.skill is None:
            return await super()._find_target(call)
        return await find_script(self._ctx, call.binding_id, call.operation)

    async def _invoke(self, call: Invocation, *, confirmed: bool = False) -> CallOutcome:
        """调过脚本的，结束时去取产出的文件；还要先确认、没有跑的不算。"""
        outcome = await super()._invoke(call, confirmed=confirmed)
        if call.skill is not None:
            self._memory.ran = True
        return outcome

    def _record(self, call: Invocation, outcome: CallOutcome | None = None) -> dict[str, Any]:
        item = super()._record(call, outcome)
        if call.skill is not None:
            item["skill"] = _detail(call.skill, call, outcome)
        return item
