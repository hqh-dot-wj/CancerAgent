"""发布与草稿校验（docs/design/agent-v1.md 第 4、13 节）。

三步按顺序查：结构（structure.py）→ 引用、类型与可信（refs.py）→ 资源（resources.py）。
前面一步有 error 级问题就不往下查，免得一个错误引出一串问题；warning 不拦，一起返回。
"""

from __future__ import annotations

from typing import Protocol

from app.agent.dsl.graph import Graph, LimitBounds
from app.agent.enums import AgentKind
from app.agent.validation import refs, structure
from app.agent.validation.report import (
    Issue,
    IssueCode,
    IssueEdge,
    IssueLevel,
    has_errors,
    make_issue,
)

__all__ = [
    "Issue",
    "IssueCode",
    "IssueEdge",
    "IssueLevel",
    "ResourceCheck",
    "has_errors",
    "make_issue",
    "validate_draft",
    "validate_for_publish",
]


class ResourceCheck(Protocol):
    """资源校验（第 13.3 节），A2 在 validation/resources.py 里实现。

    按谁的权限查由实现自己持有：发布用发布人，调试用调试人。
    with_permissions 为假时只查存在性，为真时连使用权一起查。
    """

    async def check(
        self, graph: Graph, *, kind: AgentKind, with_permissions: bool
    ) -> list[Issue]: ...


async def validate_draft(
    graph: Graph, *, kind: AgentKind, bounds: LimitBounds, resources: ResourceCheck
) -> list[Issue]:
    """保存草稿时用：资源只查存在性，免得每次自动保存都扫一遍授权表。

    bounds 是这种智能体的 limits 可调范围（dsl.limit_bounds 按平台配置算），
    结构校验据此查图上的 limits。
    """
    return await _validate(graph, kind, bounds, resources, with_permissions=False)


async def validate_for_publish(
    graph: Graph, *, kind: AgentKind, bounds: LimitBounds, resources: ResourceCheck
) -> list[Issue]:
    """发布、调试运行、按发布标准检查草稿时用：资源连使用权一起查。"""
    return await _validate(graph, kind, bounds, resources, with_permissions=True)


async def _validate(
    graph: Graph,
    kind: AgentKind,
    bounds: LimitBounds,
    resources: ResourceCheck,
    *,
    with_permissions: bool,
) -> list[Issue]:
    issues = structure.check_structure(graph, kind, bounds)
    if has_errors(issues):
        return issues
    issues = [*issues, *refs.check_refs(graph, kind)]
    if has_errors(issues):
        return issues
    found = await resources.check(graph, kind=kind, with_permissions=with_permissions)
    return [*issues, *found]
