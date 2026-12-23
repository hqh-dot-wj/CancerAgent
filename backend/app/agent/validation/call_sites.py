"""图里的调用点和智能体工具的取值（docs/design/agent-v1.md 第 28.1、28.4 节）。不查库。

调用点（快照 subflows 的键，runtime 按它取锁定的版本）：

- 子流程节点：节点 id；
- 智能体节点的每个智能体工具：「节点 id/目标智能体 id」，目标 id 用配置里的原文。

agent_id 为空的不算调用点：子流程的由取值校验报 FIELD_REQUIRED，智能体工具的由这里报。
同一个节点里重复的目标只有第一个算调用点，后面的报 FIELD_INVALID（调用点要唯一）。

智能体工具的取值（agent_tool_issues，从资源校验这一步调，保存草稿时也报）：

- name 必填（FIELD_REQUIRED），匹配 ^[a-z][a-z0-9_]{0,31}$ 且不含 __（FIELD_INVALID：
  工具的函数名都带 __，两边不会撞名），不是技能的三个函数名（HANDLE_RESERVED，参数 name，
  store-v1.md 10.2），同一节点里不重复（NAME_DUPLICATE，参数 name）；
- agent_id 必填（FIELD_REQUIRED），同一节点里不重复（FIELD_INVALID，报在后出现的那个上）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.agent.dsl import AgentNode, AgentTool, Graph, SubflowConfig, SubflowNode
from app.agent.validation.agent_targets import canonical_id
from app.agent.validation.common import Found, blank
from app.agent.validation.report import Issue, IssueCode
from app.toolhub.service import SKILL_FUNCTION_NAMES

__all__ = [
    "AGENT_TOOLS_PATH",
    "SUBFLOW_AGENT_PATH",
    "CallSite",
    "agent_tool_issues",
    "agent_tool_site",
    "graph_call_sites",
    "snapshot_agents",
]

SUBFLOW_AGENT_PATH = "/config/agent_id"
AGENT_TOOLS_PATH = "/config/agent_tools"
# 给模型的函数名；工具的函数名都带 __，智能体工具的不能带
FUNCTION_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
TOOL_NAME_SEPARATOR = "__"
# 说明里要写出是哪个名字的问题码
_NAMED_CODES = frozenset({IssueCode.NAME_DUPLICATE, IssueCode.HANDLE_RESERVED})


@dataclass(frozen=True, slots=True)
class CallSite:
    """一个调用点。subflow 只有子流程节点有：输入输出要按目标核对；path 是目标问题的位置。"""

    key: str
    node_id: str
    agent_id: str
    path: str
    subflow: SubflowConfig | None = None

    @property
    def target(self) -> str:
        """目标智能体 id 的规范写法。"""
        return canonical_id(self.agent_id)


def agent_tool_site(node_id: str, agent_id: str) -> str:
    """智能体工具的调用点：节点 id/目标智能体 id（配置里的原文）。"""
    return f"{node_id}/{agent_id}"


def _tool_sites(node: AgentNode) -> list[CallSite]:
    seen: set[str] = set()
    sites: list[CallSite] = []
    for index, tool in enumerate(node.config.agent_tools):
        if blank(tool.agent_id) or tool.agent_id in seen:
            continue
        seen.add(tool.agent_id)
        path = f"{AGENT_TOOLS_PATH}/{index}/agent_id"
        key = agent_tool_site(node.id, tool.agent_id)
        sites.append(CallSite(key, node.id, tool.agent_id, path))
    return sites


def graph_call_sites(graph: Graph) -> tuple[CallSite, ...]:
    """按节点顺序列出调用点，问题也就按节点顺序报。"""
    sites: list[CallSite] = []
    for node in graph.nodes:
        if isinstance(node, SubflowNode) and not blank(node.config.agent_id):
            config = node.config
            sites.append(CallSite(node.id, node.id, config.agent_id, SUBFLOW_AGENT_PATH, config))
        elif isinstance(node, AgentNode):
            sites.extend(_tool_sites(node))
    return tuple(sites)


def snapshot_agents(sites: Iterable[CallSite]) -> list[str]:
    """快照 resources.agents：目标智能体 id（规范写法），去重，按第一次出现的顺序。"""
    return list(dict.fromkeys(site.target for site in sites))


# ---------------------------------------------------------------- 智能体工具的取值


def _name_issue(name: str, seen: set[str]) -> IssueCode | None:
    if not name:
        return IssueCode.FIELD_REQUIRED
    if FUNCTION_NAME_RE.fullmatch(name) is None or TOOL_NAME_SEPARATOR in name:
        return IssueCode.FIELD_INVALID
    if name in SKILL_FUNCTION_NAMES:
        return IssueCode.HANDLE_RESERVED
    return IssueCode.NAME_DUPLICATE if name in seen else None


def _tool_values(found: Found, tools: Iterable[AgentTool]) -> None:
    names: set[str] = set()
    targets: set[str] = set()
    for index, tool in enumerate(tools):
        base = f"{AGENT_TOOLS_PATH}/{index}"
        code = _name_issue(tool.name, names)
        if code is not None:
            params = {"name": tool.name} if code in _NAMED_CODES else {}
            found.report(code, f"{base}/name", **params)
        if blank(tool.agent_id):
            found.report(IssueCode.FIELD_REQUIRED, f"{base}/agent_id")
        elif tool.agent_id in targets:
            found.report(IssueCode.FIELD_INVALID, f"{base}/agent_id")
        names.add(tool.name)
        targets.add(tool.agent_id)


def agent_tool_issues(graph: Graph) -> list[Issue]:
    issues: list[Issue] = []
    for node in graph.nodes:
        if isinstance(node, AgentNode) and node.config.agent_tools:
            found = Found(node.id)
            _tool_values(found, node.config.agent_tools)
            issues.extend(found.issues)
    return issues
