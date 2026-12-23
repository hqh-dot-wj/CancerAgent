"""资源校验（docs/design/agent-v1.md 第 13.3、13.4 节）：图里引用的模型、路由、知识库和工具。

先按类型把引用收齐，每类一次批量查询：
- 模型和路由：model_hub.targets.describe_targets，使用权按 model 类资源算。节点选的模型、
  备用模型之外，检索参数里另选的重排模型、查询改写模型也算：运行时原样传给知识库检索，
  不查就能借它调用没有使用权的模型；
- 知识库：经 IAM 的知识库解析器取 ResourceRef，取不到就是不存在；使用权同上。
  解析器协议只有按 id 取一个的接口（会话不能并发），去重后每个库查一次；
- 工具绑定、操作和 HTTP 目标（M2.3）：经 toolhub 查，规则在 tool_resources.py；图里用不到时
  不调 toolhub；
- 子流程节点和智能体工具的目标（M2.4）：规则在 subflows.py，经 AgentLookup 查（默认查本模块
  的表）；图里没有调用点时不查。保存草稿时只查目标在不在、发布没有，目标的输入输出、能否暂停、
  调用链要查过使用权才查。智能体工具的取值（函数名、目标必填）也在这一步报，保存草稿时照样报。

with_permissions 为假时只查存在、状态和能力，不查使用权：保存草稿很频繁，不扫授权表。
principal 为 None 表示「按谁的权限查」的那个人已经不在了（停用、删除），什么都不能用。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.dsl import (
    AgentNode,
    AnyNode,
    Graph,
    JsonResponseFormat,
    KnowledgeRetrievalNode,
    LlmNode,
    ModelSelection,
    ParameterExtractorNode,
    QuestionClassifierNode,
    SkillNode,
    Snapshot,
    SnapshotBinding,
    SnapshotResources,
)
from app.agent.enums import AgentKind
from app.agent.validation.agent_targets import AgentLookup, SqlAgentLookup
from app.agent.validation.call_sites import graph_call_sites, snapshot_agents
from app.agent.validation.ordering import node_order
from app.agent.validation.report import Issue, IssueCode, make_issue
from app.agent.validation.subflows import SubflowCheck
from app.agent.validation.tool_resources import ToolhubCheck
from app.agent.validation.tool_uses import graph_tool_uses
from app.iam.permissions import ResourceType
from app.iam.ports import GrantStore
from app.iam.principal import Principal
from app.iam.resource_deps import batch_allowed_actions
from app.iam.resources import BoundResources, ResourceRef
from app.knowledge.schemas.common import RetrievalOptions
from app.model_hub.domain import ModelCapability, ModelCategory
from app.model_hub.targets import TargetDescription, describe_targets
from app.toolhub.service import ToolhubService

__all__ = [
    "JSON_OUTPUT",
    "TOOL_CALLING",
    "KbUse",
    "ModelUse",
    "Need",
    "ResourceChecker",
    "ResourceUse",
    "graph_uses",
    "snapshot_uses",
]

USE_ACTION = "use"
MODEL_PATH = "/config/model/model_or_route"
RERANK_FIELD = "rerank_model_or_route"
QUERY_FIELD = "query_model_or_route"
# 智能体、大模型、分类、提取节点和查询改写都调对话模型；类别不对的报能力缺失，参数里写类别
CHAT_CATEGORY = ModelCategory.LLM


@dataclass(frozen=True, slots=True)
class Need:
    """一项能力要求：模型有 any_of 里任一能力就满足；label 写进问题的 capability 参数。"""

    label: str
    any_of: frozenset[ModelCapability]


# 大模型节点的 JSON 输出、问题分类、参数提取要结构化输出；智能体节点带工具要函数调用
JSON_OUTPUT = Need(
    ModelCapability.JSON_SCHEMA.value,
    frozenset({ModelCapability.JSON_SCHEMA, ModelCapability.JSON_OBJECT}),
)
TOOL_CALLING = Need(ModelCapability.TOOL_CALL.value, frozenset({ModelCapability.TOOL_CALL}))


@dataclass(frozen=True, slots=True)
class ModelUse:
    """图里一处模型引用：category 是要求的类别，needs 是要求的能力。

    快照清单里的没有位置，也不知道是哪种用法：node_id、path、category 都是 None，
    复查只看存在、状态和使用权。
    """

    target: str
    node_id: str | None = None
    path: str | None = None
    category: ModelCategory | None = None
    needs: tuple[Need, ...] = ()


@dataclass(frozen=True, slots=True)
class KbUse:
    kb_id: str
    node_id: str | None = None
    path: str | None = None


type ResourceUse = ModelUse | KbUse


# ---------------------------------------------------------------- 收集引用


def _chat_use(target: str, node_id: str, path: str, needs: tuple[Need, ...]) -> ModelUse:
    return ModelUse(target, node_id, path, category=CHAT_CATEGORY, needs=needs)


def _selection_uses(
    node_id: str, model: ModelSelection, fallbacks: Sequence[str], needs: tuple[Need, ...]
) -> list[ModelUse]:
    """没选模型时不算引用（发布时由结构校验报必填）；备用模型逐个算，空串也算，好报出来。"""
    uses: list[ModelUse] = []
    if model.model_or_route:
        uses.append(_chat_use(model.model_or_route, node_id, MODEL_PATH, needs))
    for index, target in enumerate(fallbacks):
        uses.append(_chat_use(target, node_id, f"/config/fallback_models/{index}", needs))
    return uses


def _model_uses(node: AnyNode) -> list[ModelUse]:
    if isinstance(node, AgentNode):
        config = node.config
        # 绑了工具、技能，配了智能体工具，都要把函数交给模型
        functions = config.tool_binding_ids or config.skill_binding_ids or config.agent_tools
        needs = (TOOL_CALLING,) if functions else ()
        return _selection_uses(node.id, config.model, config.fallback_models, needs)
    if isinstance(node, LlmNode):
        json_output = isinstance(node.config.response_format, JsonResponseFormat)
        needs = (JSON_OUTPUT,) if json_output else ()
        return _selection_uses(node.id, node.config.model, node.config.fallback_models, needs)
    if isinstance(node, QuestionClassifierNode | ParameterExtractorNode):
        return _selection_uses(node.id, node.config.model, (), (JSON_OUTPUT,))
    if isinstance(node, SkillNode):
        structured = () if node.config.output_schema is None else (JSON_OUTPUT,)
        return _selection_uses(node.id, node.config.model, (), (TOOL_CALLING, *structured))
    return []


def _retrieval_model_uses(node_id: str, options: RetrievalOptions, prefix: str) -> list[ModelUse]:
    """检索参数里另选的模型：填了就算，不看 rerank、rewrite_query 开没开，规则简单一致。"""
    picked = (
        (options.rerank_model_or_route, RERANK_FIELD, ModelCategory.RERANK),
        (options.query_model_or_route, QUERY_FIELD, CHAT_CATEGORY),
    )
    return [
        ModelUse(target, node_id, f"{prefix}/{field}", category=category)
        for target, field, category in picked
        if target
    ]


def _knowledge_uses(node: AnyNode) -> list[ResourceUse]:
    """自带检索、知识检索节点：选的知识库，以及检索参数里另选的模型。"""
    if isinstance(node, AgentNode) and node.config.knowledge is not None:
        knowledge = node.config.knowledge
        ids, options, prefix = knowledge.kb_ids, knowledge.options, "/config/knowledge"
    elif isinstance(node, KnowledgeRetrievalNode):
        ids, options, prefix = node.config.kb_ids, node.config.options, "/config"
    else:
        return []
    kbs: list[ResourceUse] = [
        KbUse(kb_id, node.id, f"{prefix}/kb_ids/{index}") for index, kb_id in enumerate(ids)
    ]
    return [*kbs, *_retrieval_model_uses(node.id, options, f"{prefix}/options")]


def graph_uses(graph: Graph) -> tuple[ResourceUse, ...]:
    """按节点顺序列出引用，问题也就按节点顺序报。"""
    uses: list[ResourceUse] = []
    for node in graph.nodes:
        uses.extend(_model_uses(node))
        uses.extend(_knowledge_uses(node))
    return tuple(uses)


def snapshot_uses(resources: SnapshotResources) -> tuple[ResourceUse, ...]:
    """快照的复查清单：models 是模型 ID，routes 是路由别名，都是 describe_targets 认的原文。"""
    models = [ModelUse(target) for target in (*resources.models, *resources.routes)]
    kbs = [KbUse(kb_id) for kb_id in resources.knowledge_bases]
    return (*models, *kbs)


def _distinct(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(values))


# ---------------------------------------------------------------- 判定


@dataclass(frozen=True, slots=True)
class _Allowed:
    """查使用权时各资源上的动作；键是 IAM 的资源 ID。"""

    models: dict[str, frozenset[str]]
    kbs: dict[str, frozenset[str]]


def _issue(code: IssueCode, use: ResourceUse, params: dict[str, str]) -> Issue:
    return make_issue(code, node_id=use.node_id, path=use.path, params=params)


def _missing_capabilities(use: ModelUse, found: TargetDescription) -> list[str]:
    """类别不对时写要求的类别（llm、rerank），能力不够时写能力；不知道用法的不查。"""
    missing = [need.label for need in use.needs if not need.any_of & found.capabilities]
    if use.category is not None and found.category != use.category:
        return [use.category.value, *missing]
    return missing


def _model_issues(
    use: ModelUse, found: TargetDescription | None, allowed: _Allowed | None
) -> list[Issue]:
    params = {"model": use.target}
    if found is None:
        return [_issue(IssueCode.MODEL_NOT_FOUND, use, params)]
    issues: list[Issue] = []
    if not found.enabled:
        issues.append(_issue(IssueCode.MODEL_DISABLED, use, params))
    for capability in _missing_capabilities(use, found):
        detail = {**params, "capability": capability}
        issues.append(_issue(IssueCode.MODEL_CAPABILITY_MISSING, use, detail))
    if allowed is not None and USE_ACTION not in allowed.models.get(found.resource_id, ()):
        issues.append(_issue(IssueCode.MODEL_NOT_USABLE, use, params))
    return issues


def _kb_issues(use: KbUse, found: ResourceRef | None, allowed: _Allowed | None) -> list[Issue]:
    params = {"kb_id": use.kb_id}
    if found is None:
        return [_issue(IssueCode.KB_NOT_FOUND, use, params)]
    if allowed is not None and USE_ACTION not in allowed.kbs.get(found.resource_id, ()):
        return [_issue(IssueCode.KB_NOT_USABLE, use, params)]
    return []


# ---------------------------------------------------------------- 检查器


class ResourceChecker:
    """ResourceCheck 的实现。grants、resources 要和 session 是同一个数据库会话。

    同一个检查器里，模型和路由的描述、工具绑定的描述、调用目标各只查一次：发布时先校验、
    再编译快照。toolhub、agent_id 只在图里用到工具或 HTTP 请求时才需要，缺了抛
    ToolhubUnavailableError；agent_id 也是子流程调用链判环的起点。agents 不传时按 session
    查本模块的表，单元测试换成替身。
    """

    def __init__(
        self,
        session: AsyncSession,
        *,
        principal: Principal | None,
        grants: GrantStore,
        resources: BoundResources,
        toolhub: ToolhubService | None = None,
        agent_id: str | None = None,
        agents: AgentLookup | None = None,
    ) -> None:
        self._session = session
        self._principal = principal
        self._grants = grants
        self._resources = resources
        self._described: dict[str, TargetDescription] = {}
        self._asked: set[str] = set()
        self._tools = ToolhubCheck(toolhub, agent_id=agent_id, principal=principal)
        lookup = SqlAgentLookup(session) if agents is None else agents
        self._agents = SubflowCheck(lookup, principal=principal, grants=grants, agent_id=agent_id)

    async def check(self, graph: Graph, *, kind: AgentKind, with_permissions: bool) -> list[Issue]:
        return await self._check(graph, kind, with_permissions=with_permissions, pinned=None)

    async def check_version(self, snapshot: Snapshot) -> list[Issue]:
        """回滚（第 12.4 节）：按发布的标准复查目标版本的图，连使用权一起查。

        子流程、智能体工具按快照里锁定的版本核对，不按目标现在的当前版本：回滚以后跑的是
        锁定的版本，目标后来改了输入输出也不影响。
        """
        graph, kind = snapshot.graph, snapshot.kind
        return await self._check(graph, kind, with_permissions=True, pinned=snapshot.subflows)

    async def _check(
        self,
        graph: Graph,
        kind: AgentKind,
        *,
        with_permissions: bool,
        pinned: Mapping[str, str] | None,
    ) -> list[Issue]:
        issues = await self.check_uses(graph_uses(graph), with_permissions=with_permissions)
        tools = await self._tools.check(graph, kind, with_permissions=with_permissions)
        agents = await self._agents.check(
            graph, kind, with_permissions=with_permissions, pinned=pinned
        )
        extra = [*tools, *agents]
        return node_order(graph, [*issues, *extra]) if extra else issues

    async def check_snapshot(self, resources: SnapshotResources) -> list[Issue]:
        """运行时复查：按快照的清单查存在、状态和使用权，问题不带节点位置。

        清单里不记用法，类别和能力在发布时查过，这里不再查。
        """
        return await self.check_uses(snapshot_uses(resources), with_permissions=True)

    async def recheck(self, snapshot: Snapshot) -> list[Issue]:
        """运行时复查整份快照：清单里的模型、知识库同 check_snapshot，不带节点位置；
        工具绑定、操作和 HTTP 目标按快照的图和 bindings 查，带节点位置（第 13.4 节）；
        resources.agents 里的智能体和 subflows 里的版本见 subflows.py（M2.4）。
        """
        issues = await self.check_snapshot(snapshot.resources)
        tools = await self._tools.check_snapshot(snapshot)
        return [*issues, *tools, *await self._agents.check_snapshot(snapshot)]

    async def check_uses(
        self, uses: Sequence[ResourceUse], *, with_permissions: bool
    ) -> list[Issue]:
        model_uses = [use for use in uses if isinstance(use, ModelUse)]
        kb_uses = [use for use in uses if isinstance(use, KbUse)]
        described = await self._describe([use.target for use in model_uses])
        kbs = await self._resolve_kbs(_distinct(use.kb_id for use in kb_uses))
        allowed = await self._allowed(described, kbs) if with_permissions else None
        issues: list[Issue] = []
        for use in uses:
            if isinstance(use, ModelUse):
                issues.extend(_model_issues(use, described.get(use.target), allowed))
            else:
                issues.extend(_kb_issues(use, kbs.get(use.kb_id), allowed))
        return issues

    async def snapshot_resources(self, graph: Graph) -> SnapshotResources:
        """校验通过以后编译快照用：按描述把模型和路由分开，路由记别名；
        工具绑定和 HTTP 凭据记 ID，调用的智能体记规范的 ID，都按图里第一次出现的顺序。
        """
        uses = graph_uses(graph)
        tools = graph_tool_uses(graph)
        targets = _distinct(use.target for use in uses if isinstance(use, ModelUse))
        described = await self._describe(targets)
        routes = [t for t in targets if t in described and described[t].kind == "route"]
        return SnapshotResources(
            models=[target for target in targets if target not in routes],
            routes=routes,
            knowledge_bases=_distinct(use.kb_id for use in uses if isinstance(use, KbUse)),
            bindings=tools.binding_ids,
            http_credentials=tools.credential_ids,
            agents=snapshot_agents(graph_call_sites(graph)),
        )

    async def snapshot_bindings(self, graph: Graph) -> dict[str, SnapshotBinding]:
        """快照的 bindings（第 12.3 节）：用到的每个绑定和其中给模型或工具节点用的操作。"""
        return await self._tools.snapshot_bindings(graph)

    async def snapshot_subflows(self, graph: Graph) -> dict[str, str]:
        """快照的 subflows（第 12.3、28.4 节）：调用点 → 目标在校验时的当前版本 id。"""
        return await self._agents.snapshot_subflows(graph)

    async def _describe(self, targets: Collection[str]) -> dict[str, TargetDescription]:
        wanted = _distinct(targets)
        missing = [target for target in wanted if target not in self._asked]
        if missing:
            self._described.update(await describe_targets(self._session, missing))
            self._asked.update(missing)
        return {target: self._described[target] for target in wanted if target in self._described}

    async def _resolve_kbs(self, kb_ids: Sequence[str]) -> dict[str, ResourceRef]:
        resolver = self._resources.resolver(ResourceType.KNOWLEDGE_BASE)
        if resolver is None:
            return {}
        found: dict[str, ResourceRef] = {}
        for kb_id in kb_ids:
            ref = await resolver.get_resource(kb_id)
            if ref is not None:
                found[kb_id] = ref
        return found

    async def _allowed(
        self, described: dict[str, TargetDescription], kbs: dict[str, ResourceRef]
    ) -> _Allowed:
        """两类资源各查一次授权表；人已经不在了就什么动作都没有。"""
        if self._principal is None:
            return _Allowed(models={}, kbs={})
        model_refs = {
            item.resource_id: ResourceRef(
                ResourceType.MODEL, item.resource_id, owner_id=None, name=item.name
            )
            for item in described.values()
        }
        models = await batch_allowed_actions(self._principal, self._grants, model_refs.values())
        kb_actions = await batch_allowed_actions(self._principal, self._grants, kbs.values())
        return _Allowed(models=models, kbs=kb_actions)
