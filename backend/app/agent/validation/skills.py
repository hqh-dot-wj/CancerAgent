"""技能绑定的校验（docs/design/store-v1.md 10.3、11.2）。不查库，由 tool_resources.py 调用。

- 该选技能的地方（技能节点、智能体节点的 skill_binding_ids）选了别的工具：SKILL_BINDING_INVALID；
  反过来，工具节点、tool_binding_ids 选了技能：FIELD_INVALID，都报在选绑定的位置；
- 绑定不存在的不管类型，由 toolhub 的问题码报；类型不对的不再报别的问题；
- 同一个智能体节点里两个技能同名：NAME_DUPLICATE（参数 name），报在后一个上。模型按名字选技能，
  同名的分不清。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import replace

from app.agent.validation.report import Issue, IssueCode, make_issue
from app.agent.validation.tool_uses import BindingUse, ToolUses
from app.toolhub.service import OperationDescriptor, SkillDescriptor

__all__ = ["Skills", "skill_name_issues", "split_by_kind", "with_scripts"]

type Skills = Mapping[str, SkillDescriptor]


def split_by_kind(
    uses: ToolUses, skills: Skills, missing: Collection[str]
) -> tuple[list[Issue], ToolUses]:
    """类型不对的报出来，其余的接着查。missing 是不存在的绑定。"""
    issues: list[Issue] = []
    kept: list[BindingUse] = []
    for use in uses.bindings:
        if use.binding_id in missing or use.skill == (use.binding_id in skills):
            kept.append(use)
            continue
        code = IssueCode.SKILL_BINDING_INVALID if use.skill else IssueCode.FIELD_INVALID
        issues.append(make_issue(code, node_id=use.node_id, path=use.path))
    return issues, replace(uses, bindings=tuple(kept))


def skill_name_issues(uses: ToolUses, skills: Skills) -> list[Issue]:
    seen: set[tuple[str, str]] = set()
    issues: list[Issue] = []
    for use in uses.bindings:
        skill = skills.get(use.binding_id) if use.skill else None
        if skill is None:
            continue
        key = (use.node_id, skill.name)
        if key in seen:
            params = {"name": skill.name}
            issues.append(
                make_issue(
                    IssueCode.NAME_DUPLICATE, node_id=use.node_id, path=use.path, params=params
                )
            )
        seen.add(key)
    return issues


def with_scripts(
    described: Mapping[str, tuple[OperationDescriptor, ...]], skills: Skills
) -> dict[str, tuple[OperationDescriptor, ...]]:
    """技能绑定的操作换成它的脚本：能不能暂停、快照记哪些操作都按它算。"""
    scripts = {
        binding_id: tuple(item.descriptor for item in skill.scripts)
        for binding_id, skill in skills.items()
    }
    return {**described, **scripts}
