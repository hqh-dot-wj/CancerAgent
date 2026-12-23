"""绑定的技能和给模型的三个函数（docs/design/store-v1.md 10.2、10.3），智能体节点（agent-loop/2）
和技能节点共用；一轮回复里的调用怎么处理在 skill_turn.py。

- 技能取配置里的绑定，内容取 describe_skills 现在给的：快照里没有的、现在没给出的让节点失败
  （TOOL_UNAVAILABLE）。脚本按现在的描述来，升级以后新增的也能用；要不要确认，快照记的和现在的
  描述有一个为真就要。
- 函数：绑了技能才给 activate_skill、read_skill_file，有技能带脚本时才给 run_skill_script；
  技能名是枚举，run_skill_script 只列带脚本的。技能节点的技能一开始就是激活的，不给 activate_skill。
- 激活给的是 SKILL.md 的正文，后面接技能目录的文件列表和可以运行的脚本。
- SkillMemory 记下激活过哪些技能的哪个版本、跑没跑过脚本，随暂停保存：同一个版本再次激活只回一句话，
  暂停期间升级过的给新的说明；跑过脚本的节点结束时才取产出的文件。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any

from app.agent.dsl import SnapshotBinding
from app.model_hub.domain import ToolSpec
from app.runtime.engine.context import NodeContext, NodeExecutionError
from app.runtime.enums import RunErrorCode
from app.runtime.harness.prompting import SkillSource, skill_catalog
from app.runtime.tool_calls import TRUNCATED_NOTE, CallOutcome, ToolTarget, outcome_of
from app.toolhub.service import (
    ACTIVATE_SKILL,
    READ_SKILL_FILE,
    RUN_SKILL_SCRIPT,
    SkillDescriptor,
    SkillScript,
    ToolCallResult,
)

__all__ = [
    "NO_SKILLS",
    "PATH_PARAM",
    "SCRIPT_INPUTS",
    "SCRIPT_PARAM",
    "SKILL_PARAM",
    "BoundSkill",
    "SkillMemory",
    "SkillTable",
    "activate",
    "find_script",
    "load_skills",
]

SKILL_PARAM = "skill"
PATH_PARAM = "path"
SCRIPT_PARAM = "script"
SCRIPT_INPUTS = ("args", "files")

# 激活给的就是它的正文，列文件时不再列，免得又读一遍
INSTRUCTIONS_FILE = "SKILL.md"
# 激活时最多列出的文件（一个包最多 500 个条目）
LISTED_FILES_MAX = 200
FILES_TITLE = "技能目录里的文件，用 read_skill_file 读："
SCRIPTS_TITLE = "可以运行的脚本，用 run_skill_script 运行："
SIDE_EFFECT = "有副作用"
NO_SIDE_EFFECT = "没有副作用"

_DESCRIPTIONS: Mapping[str, str] = MappingProxyType(
    {
        ACTIVATE_SKILL: (
            "读一个技能的说明：怎么做、技能目录里有哪些文件、可以运行哪些脚本。"
            "任务和技能的描述相符时先调它，再按说明做。"
        ),
        READ_SKILL_FILE: (
            "读一个文本文件：技能目录里的写相对路径，工作区里的以 /workspace/ 开头。"
            "最多返回 32 KiB；二进制文件只给类型和大小。"
        ),
        RUN_SKILL_SCRIPT: (
            "运行技能的一个脚本。脚本在工作区 /workspace 里跑，写下的文件后面的脚本还能用，"
            "要交给用户的文件写到 /workspace/outputs/。有副作用的脚本，运行前系统会请用户确认。"
        ),
    }
)
_PATH_SCHEMA: Mapping[str, Any] = MappingProxyType(
    {
        "type": "string",
        "description": "如 references/format.md，或者 /workspace/outputs/report.md",
    }
)
_SCRIPT_SCHEMA: Mapping[str, Any] = MappingProxyType(
    {"type": "string", "description": "脚本名，或者它在技能目录下的路径"}
)


# ---------------------------------------------------------------- 绑定的技能


@dataclass(frozen=True, slots=True)
class BoundSkill:
    """一个绑定的技能：现在的描述，和快照里记着要确认的脚本。"""

    descriptor: SkillDescriptor
    confirmed: frozenset[str] = frozenset()

    @property
    def binding_id(self) -> str:
        return self.descriptor.binding_id

    @property
    def name(self) -> str:
        return self.descriptor.name

    @property
    def source(self) -> SkillSource:
        return SkillSource(self.name, self.descriptor.package_id, self.descriptor.version)

    def script(self, wanted: object) -> SkillScript | None:
        """先按脚本名找，再按技能目录下的路径找。"""
        scripts = self.descriptor.scripts
        named = (item for item in scripts if item.descriptor.operation == wanted)
        return next(named, None) or next((item for item in scripts if item.path == wanted), None)

    def target(self, script: SkillScript) -> ToolTarget:
        descriptor = script.descriptor
        confirm = descriptor.requires_confirmation or descriptor.operation in self.confirmed
        return ToolTarget(descriptor, RUN_SKILL_SCRIPT, confirm)


@dataclass(frozen=True, slots=True)
class SkillTable:
    """技能名 → 技能；functions 是给模型的函数，没绑技能时一个都没有。"""

    skills: Mapping[str, BoundSkill]
    functions: Mapping[str, ToolSpec]

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(self.functions.values())

    @property
    def catalog(self) -> str:
        """放在系统提示词末尾的技能目录；没绑技能时是空串。"""
        items = self.skills.values()
        return skill_catalog([(item.name, item.descriptor.description) for item in items])

    def find(self, name: object) -> BoundSkill | None:
        return self.skills.get(name) if isinstance(name, str) else None


NO_SKILLS = SkillTable(MappingProxyType({}), MappingProxyType({}))


def _parameters(
    skills: Sequence[BoundSkill],
    required: Mapping[str, Any],
    optional: Mapping[str, Any] = MappingProxyType({}),
) -> dict[str, Any]:
    """三个函数的第一个参数都是技能名，枚举。"""
    names = {"type": "string", "enum": [skill.name for skill in skills], "description": "技能名"}
    return {
        "type": "object",
        "properties": {SKILL_PARAM: names, **required, **optional},
        "required": [SKILL_PARAM, *required],
        "additionalProperties": False,
    }


def _script_inputs(skills: Sequence[BoundSkill]) -> dict[str, Any]:
    """args、files 的结构取脚本自己的输入结构：toolhub 给每个脚本的都一样，取第一个。"""
    script = next(script for skill in skills for script in skill.descriptor.scripts)
    properties = script.descriptor.input_schema.get("properties") or {}
    return {name: properties[name] for name in SCRIPT_INPUTS if name in properties}


def _functions(skills: Sequence[BoundSkill], *, activatable: bool) -> dict[str, ToolSpec]:
    runnable = [skill for skill in skills if skill.descriptor.scripts]
    schemas: dict[str, dict[str, Any]] = {}
    if activatable:
        schemas[ACTIVATE_SKILL] = _parameters(skills, {})
    schemas[READ_SKILL_FILE] = _parameters(skills, {PATH_PARAM: dict(_PATH_SCHEMA)})
    if runnable:
        script = {SCRIPT_PARAM: dict(_SCRIPT_SCHEMA)}
        schemas[RUN_SKILL_SCRIPT] = _parameters(runnable, script, _script_inputs(runnable))
    return {
        name: ToolSpec(name=name, description=_DESCRIPTIONS[name], input_schema=schema)
        for name, schema in schemas.items()
    }


def _confirmed(recorded: SnapshotBinding) -> frozenset[str]:
    return frozenset(item.operation for item in recorded.operations if item.requires_confirmation)


def _unavailable(message: str, binding_ids: Sequence[str]) -> NodeExecutionError:
    return NodeExecutionError(RunErrorCode.TOOL_UNAVAILABLE, f"{message} {'、'.join(binding_ids)}")


async def load_skills(
    ctx: NodeContext, binding_ids: Sequence[str], *, activatable: bool = True
) -> SkillTable:
    """配置里的技能，按配置的顺序；没绑技能时不调 toolhub。重名的只留第一个（校验会拦住）。"""
    wanted = list(dict.fromkeys(binding_ids))
    if not wanted:
        return NO_SKILLS
    recorded = ctx.meta.bindings
    missing = [binding_id for binding_id in wanted if binding_id not in recorded]
    if missing:
        raise _unavailable("发布的版本里没有技能绑定", missing)
    described = await ctx.toolhub.describe_skills(ctx.meta.agent_id, wanted)
    gone = [binding_id for binding_id in wanted if binding_id not in described]
    if gone:
        raise _unavailable("技能现在不可用，绑定", gone)
    skills: dict[str, BoundSkill] = {}
    for binding_id in wanted:
        skill = BoundSkill(described[binding_id], _confirmed(recorded[binding_id]))
        skills.setdefault(skill.name, skill)
    functions = _functions(list(skills.values()), activatable=activatable)
    return SkillTable(MappingProxyType(skills), MappingProxyType(functions))


async def find_script(ctx: NodeContext, binding_id: str, operation: str) -> ToolTarget:
    """按现在的描述重新找一个脚本（同工具操作的 find_target）；没有了的按 TOOL_UNAVAILABLE 失败。"""
    (skill,) = (await load_skills(ctx, [binding_id])).skills.values()
    script = skill.script(operation)
    if script is None:
        message = f"技能 {skill.name} 的脚本 {operation} 现在不可用"
        raise NodeExecutionError(RunErrorCode.TOOL_UNAVAILABLE, message)
    return skill.target(script)


# ---------------------------------------------------------------- 激活


def _listing(title: str, items: Sequence[str]) -> str:
    return "\n".join((title, *(f"- {item}" for item in items))) if items else ""


def _file_items(files: Sequence[str]) -> list[str]:
    shown = list(files[:LISTED_FILES_MAX])
    if len(files) > LISTED_FILES_MAX:
        shown.append(f"另有 {len(files) - LISTED_FILES_MAX} 个文件")
    return shown


def _script_item(script: SkillScript) -> str:
    """名字、路径、有没有副作用、说明；说明来自包，压成一行。"""
    descriptor = script.descriptor
    effect = SIDE_EFFECT if descriptor.side_effect else NO_SIDE_EFFECT
    head = f"{descriptor.operation}（{script.path}，{effect}）"
    about = " ".join(descriptor.description.split())
    return f"{head}：{about}" if about else head


def _instructions(skill: BoundSkill, result: ToolCallResult) -> str:
    """技能的说明，后面接技能目录里别的文件和可以运行的脚本。"""
    body = result.text.strip("\r\n")
    if result.truncated:
        body = f"{body}\n{TRUNCATED_NOTE}"
    listed = (result.data or {}).get("files") or ()
    files = [str(path) for path in listed if path != INSTRUCTIONS_FILE]
    scripts = [_script_item(script) for script in skill.descriptor.scripts]
    sections = (body, _listing(FILES_TITLE, _file_items(files)), _listing(SCRIPTS_TITLE, scripts))
    return "\n\n".join(section for section in sections if section)


async def activate(ctx: NodeContext, skill: BoundSkill, call_id: str) -> CallOutcome:
    """读技能的说明，还没加标记。智能体节点由模型来调，技能节点在开始时调一次。"""
    ctx.check_cancelled()
    outcome = outcome_of(await ctx.toolhub.activate_skill(skill.binding_id, ctx.tool_call(call_id)))
    if outcome.status != "succeeded" or outcome.result is None:
        return outcome
    return replace(outcome, content=_instructions(skill, outcome.result))


# ---------------------------------------------------------------- 一次节点执行里的记忆


@dataclass
class SkillMemory:
    """激活过的技能（名字 → 当时的版本），和跑没跑过脚本。存进 resume_data，只放 JSON 值。"""

    activated: dict[str, str] = field(default_factory=dict)
    ran: bool = False

    def is_active(self, skill: BoundSkill) -> bool:
        """现在这个版本的说明已经给过了。只给过旧版本的不算。"""
        return self.activated.get(skill.name) == skill.descriptor.version

    def activate(self, skill: BoundSkill) -> None:
        self.activated[skill.name] = skill.descriptor.version

    def to_state(self) -> dict[str, Any]:
        return {"activated": dict(self.activated), "ran": self.ran}

    @classmethod
    def from_state(cls, raw: object) -> SkillMemory:
        """认不出来的往多做一点的方向算：当作没激活过，最多再给一次说明；当作跑过脚本，最多多取一次
        产出，没有工作区时取到的是空的。"""
        state = raw if isinstance(raw, Mapping) else {}
        activated = state.get("activated")
        versions = activated if isinstance(activated, Mapping) else {}
        return cls(
            activated={str(name): str(version) for name, version in versions.items()},
            ran=state.get("ran") is not False,
        )
