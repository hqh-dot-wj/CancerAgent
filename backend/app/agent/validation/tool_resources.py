"""工具、技能绑定和 HTTP 目标的资源校验（agent-v1.md 第 12.3、13.3、13.4 节；toolhub-v1.md
第 8 节；store-v1.md 11.2）。

图里没有工具、技能、HTTP 请求节点，智能体节点也没绑工具和技能时，一次都不调 toolhub。
用到时每类一次批量调用：

- describe_bindings 一次：可调用的操作。查智能体节点暴露的函数数、工具节点的参数和输出（tools.py），
  也是编快照 bindings 的依据，同一个检查器里只取一次；
- describe_skills 一次：图里用到的绑定哪些是技能、各有哪些脚本（store-v1.md 11.2，skills.py）；
- check_bindings 一次：智能体节点、技能按绑定整体查（operation 为 None），工具节点查选的操作，
  问题码按名字对到 IssueCode。保存草稿时（with_permissions 为假）照样调用，丢掉 TOOL_NOT_USABLE：
  保存草稿只查存在和状态，不报使用权（13.3）。toolhub 查到没有使用权就不再往下查，这些引用只查
  定义；
- check_http_target 没有批量接口：按 (地址模板, 凭据) 去重后并发调用，保存草稿时也查。

按谁的权限查的人已经不在了（principal 为 None，比如回滚时目标版本的发布人已停用）：不调
check_bindings，绑定存在的报 TOOL_NOT_USABLE，不存在的报 TOOL_BINDING_NOT_FOUND。

问题的位置：智能体节点在 /config/tool_binding_ids/{i}、/config/skill_binding_ids/{i}；技能节点在
/config/skill_binding_id；工具节点绑定一级的在 /config/binding_id，操作一级的在
/config/operation；HTTP 请求节点地址的在 /config/url，凭据的在 /config/auth/credential_id。
参数：binding_id、operation（智能体节点整体查时为空串）；HTTP 的选了凭据时带 credential_id。
查到 toolhub 问题的工具节点不再查定义：先把绑定和操作修好。

运行时复查（check_snapshot）用快照的图：工具节点查它的操作，智能体节点按快照 bindings 里记的操作
逐个查（13.4），技能按绑定整体查，HTTP 请求节点查地址和凭据。问题同样带节点位置，不查定义。

容器里的节点用到要确认的操作、脚本：CONTAINER_PAUSE_UNSUPPORTED（M2.4，pausing.py），
按同一份描述判断。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

from app.agent.dsl import AgentNode, Graph, Snapshot, SnapshotBinding, ToolNode
from app.agent.dsl.scope import available_variables, nodes_by_id
from app.agent.enums import AgentKind
from app.agent.validation.http import CREDENTIAL_PATH, URL_PATH
from app.agent.validation.ordering import node_order
from app.agent.validation.pausing import container_pause_issues
from app.agent.validation.report import Issue, IssueCode, make_issue
from app.agent.validation.skills import Skills, skill_name_issues, split_by_kind, with_scripts
from app.agent.validation.tool_uses import (
    BindingRef,
    BindingUse,
    Described,
    HttpTarget,
    HttpUse,
    ToolUses,
    compile_bindings,
    graph_tool_uses,
    snapshot_tool_uses,
)
from app.agent.validation.tools import functions_issue, tool_definition_issues
from app.iam.principal import Principal
from app.toolhub.service import (
    BindingIssue,
    OperationDescriptor,
    SkillDescriptor,
    ToolhubService,
)

__all__ = ["ToolhubCheck", "ToolhubUnavailableError"]

logger = logging.getLogger(__name__)

# check_bindings、check_http_target 约定会给的问题码（toolhub-v1.md 8.3、8.5）
_BINDING_CODES = frozenset(
    {
        IssueCode.TOOL_BINDING_NOT_FOUND,
        IssueCode.TOOL_REVOKED,
        IssueCode.TOOL_DISABLED,
        IssueCode.TOOL_NOT_USABLE,
        IssueCode.CREDENTIAL_NOT_FOUND,
        IssueCode.TOOL_OPERATION_NOT_FOUND,
        IssueCode.TOOL_OPERATION_REMOVED,
        IssueCode.TOOL_OPERATION_PENDING_REVIEW,
        IssueCode.FUNCTION_CONFIG_MISSING,
        IssueCode.PACKAGE_CONFIG_MISSING,
    }
)
_OPERATION_CODES = frozenset(
    {
        IssueCode.TOOL_OPERATION_NOT_FOUND,
        IssueCode.TOOL_OPERATION_REMOVED,
        IssueCode.TOOL_OPERATION_PENDING_REVIEW,
    }
)
_CREDENTIAL_CODES = frozenset(
    {IssueCode.CREDENTIAL_ORIGIN_MISMATCH, IssueCode.CREDENTIAL_NOT_FOUND}
)
_HTTP_CODES = frozenset({IssueCode.HTTP_TARGET_NOT_ALLOWED, *_CREDENTIAL_CODES})


class ToolhubUnavailableError(RuntimeError):
    """图里用到了工具或 HTTP 请求，调用方却没给 toolhub 或智能体 ID：装配错误，不是校验问题。"""


# ---------------------------------------------------------------- 问题


@dataclass(frozen=True, slots=True)
class _Findings:
    """toolhub 的回答。masked 是保存草稿时没有使用权、toolhub 没往下查的引用。"""

    described: Described
    flagged: Mapping[BindingRef, IssueCode]
    masked: frozenset[BindingRef]
    http: Mapping[HttpTarget, str]


def _known_code(raw: str, allowed: frozenset[IssueCode], fallback: IssueCode) -> IssueCode:
    """问题码按名字对到 IssueCode；不在约定里的按 fallback 报（error），并记一条日志。"""
    code = IssueCode.__members__.get(raw)
    if code is not None and code in allowed:
        return code
    logger.warning("toolhub 返回了没有约定的问题码：%s", raw)
    return fallback


def _flags(
    found: Iterable[BindingIssue], *, with_permissions: bool
) -> tuple[dict[BindingRef, IssueCode], frozenset[BindingRef]]:
    flagged: dict[BindingRef, IssueCode] = {}
    masked: set[BindingRef] = set()
    for item in found:
        ref = (item.binding_id, item.operation)
        code = _known_code(item.code, _BINDING_CODES, IssueCode.TOOL_NOT_USABLE)
        if code == IssueCode.TOOL_NOT_USABLE and not with_permissions:
            masked.add(ref)
        else:
            flagged.setdefault(ref, code)
    return flagged, frozenset(masked)


def _without_principal(
    refs: Iterable[BindingRef], described: Described | None, *, with_permissions: bool
) -> dict[BindingRef, IssueCode]:
    """人已经不在了：绑定存在就是没有使用权。described 为 None 时不知道存不存在，一律没有使用权。"""
    flagged: dict[BindingRef, IssueCode] = {}
    for ref in refs:
        if described is not None and ref[0] not in described:
            flagged[ref] = IssueCode.TOOL_BINDING_NOT_FOUND
        elif with_permissions:
            flagged[ref] = IssueCode.TOOL_NOT_USABLE
    return flagged


def _operation_level(use: BindingUse, code: IssueCode, described: Described) -> bool:
    """工具停用和操作停用是同一个码：绑定还有可调用的操作时，停用的只是这项操作。"""
    if use.operation is None:
        return False
    if code in _OPERATION_CODES:
        return True
    return code == IssueCode.TOOL_DISABLED and bool(described.get(use.binding_id))


def _binding_issue(use: BindingUse, code: IssueCode, described: Described) -> Issue:
    path = use.operation_path if _operation_level(use, code, described) else use.path
    params = {"binding_id": use.binding_id, "operation": use.operation or ""}
    return make_issue(code, node_id=use.node_id, path=path, params=params)


def _http_issue(use: HttpUse, raw: str) -> Issue:
    code = _known_code(raw, _HTTP_CODES, IssueCode.HTTP_TARGET_NOT_ALLOWED)
    on_credential = code in _CREDENTIAL_CODES and use.credential_id is not None
    path = CREDENTIAL_PATH if on_credential else URL_PATH
    params = {"credential_id": use.credential_id} if use.credential_id else {}
    return make_issue(code, node_id=use.node_id, path=path, params=params)


def _toolhub_issues(uses: ToolUses, findings: _Findings) -> list[Issue]:
    issues: list[Issue] = []
    for use in uses.bindings:
        code = findings.flagged.get(use.ref)
        if code is not None:
            issues.append(_binding_issue(use, code, findings.described))
    for http in uses.http:
        raw = findings.http.get(http.target)
        if raw is not None:
            issues.append(_http_issue(http, raw))
    return issues


def _descriptor(use: BindingUse, described: Described) -> OperationDescriptor | None:
    candidates = described.get(use.binding_id, ())
    return next((item for item in candidates if item.operation == use.operation), None)


def _operation_issues(
    graph: Graph, kind: AgentKind, node: ToolNode, *, use: BindingUse, findings: _Findings
) -> list[Issue]:
    """toolhub 没报问题、描述里却没有这项操作（两次调用之间被改了）：按操作不存在报。"""
    descriptor = _descriptor(use, findings.described)
    if descriptor is None:
        if use.ref in findings.masked:
            return []
        return [_binding_issue(use, IssueCode.TOOL_OPERATION_NOT_FOUND, findings.described)]
    variables = available_variables(graph, kind, node.id)
    types = {variable.key: variable.type for variable in variables}
    return tool_definition_issues(node, descriptor, types)


def _definition_issues(
    graph: Graph, kind: AgentKind, uses: ToolUses, findings: _Findings
) -> list[Issue]:
    nodes = nodes_by_id(graph)
    issues: list[Issue] = []
    for use in uses.bindings:
        node = nodes.get(use.node_id)
        if isinstance(node, ToolNode) and use.ref not in findings.flagged:
            issues.extend(_operation_issues(graph, kind, node, use=use, findings=findings))
    for item in graph.nodes:
        issue = functions_issue(item, findings.described) if isinstance(item, AgentNode) else None
        if issue is not None:
            issues.append(issue)
    return issues


# ---------------------------------------------------------------- 检查器


class ToolhubCheck:
    """一次发布、调试或复查里的工具检查。toolhub、agent_id 在图里用到工具或 HTTP 时才需要。"""

    def __init__(
        self,
        toolhub: ToolhubService | None,
        *,
        agent_id: str | None,
        principal: Principal | None,
    ) -> None:
        self._toolhub = toolhub
        self._agent_id = agent_id
        self._principal = principal
        self._described: dict[str, tuple[OperationDescriptor, ...]] = {}
        self._skills: dict[str, SkillDescriptor] = {}
        self._asked: set[str] = set()

    async def check(self, graph: Graph, kind: AgentKind, *, with_permissions: bool) -> list[Issue]:
        uses = graph_tool_uses(graph)
        if not uses:
            return []
        described, skills = await self.describe(uses.binding_ids)
        flagged, masked = await self._flag(
            uses.bindings, described=described, with_permissions=with_permissions
        )
        missing = {
            ref[0] for ref, code in flagged.items() if code == IssueCode.TOOL_BINDING_NOT_FOUND
        }
        mismatched, uses = split_by_kind(uses, skills, missing)
        findings = _Findings(described, flagged, masked, await self._http_codes(uses.http))
        callables = with_scripts(described, skills)
        issues = [
            *mismatched,
            *_toolhub_issues(uses, findings),
            *skill_name_issues(uses, skills),
            *_definition_issues(graph, kind, uses, findings),
            *container_pause_issues(graph, uses, callables, findings.flagged.keys()),
        ]
        return node_order(graph, issues)

    async def check_snapshot(self, snapshot: Snapshot) -> list[Issue]:
        """运行时复查：只问 toolhub 现在还能不能用，不查定义，也不取描述。"""
        uses = snapshot_tool_uses(snapshot)
        if not uses:
            return []
        flagged, masked = await self._flag(uses.bindings, described=None, with_permissions=True)
        findings = _Findings({}, flagged, masked, await self._http_codes(uses.http))
        return node_order(snapshot.graph, _toolhub_issues(uses, findings))

    async def snapshot_bindings(self, graph: Graph) -> dict[str, SnapshotBinding]:
        """编译快照用；发布时先校验过，描述已经取过，不再调 toolhub。"""
        uses = graph_tool_uses(graph)
        if not uses.bindings:
            return {}
        described, skills = await self.describe(uses.binding_ids)
        return compile_bindings(uses.bindings, with_scripts(described, skills))

    async def describe(self, binding_ids: Collection[str]) -> tuple[Described, Skills]:
        """(绑定的操作, 其中的技能)；技能绑定在前一份里是空元组。"""
        wanted = list(dict.fromkeys(binding_ids))
        missing = [binding_id for binding_id in wanted if binding_id not in self._asked]
        if missing:
            toolhub, agent_id = self._require()
            found = await toolhub.describe_bindings(agent_id, missing)
            self._described.update({key: tuple(items) for key, items in found.items()})
            self._skills.update(await toolhub.describe_skills(agent_id, missing))
            self._asked.update(missing)
        described = {key: self._described[key] for key in wanted if key in self._described}
        skills = {key: self._skills[key] for key in wanted if key in self._skills}
        return described, skills

    async def _flag(
        self, uses: Sequence[BindingUse], *, described: Described | None, with_permissions: bool
    ) -> tuple[dict[BindingRef, IssueCode], frozenset[BindingRef]]:
        refs = list(dict.fromkeys(use.ref for use in uses))
        if not refs:
            return {}, frozenset()
        if self._principal is None:
            flagged = _without_principal(refs, described, with_permissions=with_permissions)
            return flagged, frozenset()
        toolhub, agent_id = self._require()
        found = await toolhub.check_bindings(agent_id, refs, self._principal)
        return _flags(found, with_permissions=with_permissions)

    async def _http_codes(self, uses: Sequence[HttpUse]) -> dict[HttpTarget, str]:
        targets = list(dict.fromkeys(use.target for use in uses))
        if not targets:
            return {}
        toolhub, agent_id = self._require()
        codes = await asyncio.gather(
            *(
                toolhub.check_http_target(url, agent_id=agent_id, credential_id=credential)
                for url, credential in targets
            )
        )
        return {
            target: code for target, code in zip(targets, codes, strict=True) if code is not None
        }

    def _require(self) -> tuple[ToolhubService, str]:
        if self._toolhub is None or self._agent_id is None:
            raise ToolhubUnavailableError("图里用到了工具或 HTTP 请求，但没有装配 toolhub")
        return self._toolhub, self._agent_id
