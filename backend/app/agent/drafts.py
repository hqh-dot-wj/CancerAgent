"""草稿（docs/design/agent-v1.md 第 2.10、4、12.2 节）：读写草稿、ETag、保存时就拒绝的结构错误。

- ETag 由 draft_revision 生成；保存、覆盖草稿各加 1，都要带 If-Match；
- 保存只拒绝结构错误：dsl_version 不认识、图的类型和智能体不一致、节点 id 重复、连线重复、
  超过数量上限。其余问题随响应返回，不阻止保存；资源只查存在性，不查使用权；
- 前端自动保存很频繁，保存不记审计，只记最后编辑人。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from app.agent import repo
from app.agent.agents_service import (
    AgentContext,
    agent_id_of,
    current_version_of,
    has_unpublished_changes,
    lock_for_write,
)
from app.agent.dsl import (
    MAX_CONVERSATION_VARIABLES,
    MAX_EDGES,
    MAX_GRAPH_BYTES,
    MAX_NODES,
    Graph,
    LimitBounds,
    SnapshotLimits,
    UnsupportedDslVersionError,
    graph_hash,
    graph_shape,
    limit_bounds,
    migrate_graph,
)
from app.agent.dsl.node_refs import used_variables
from app.agent.enums import AgentKind
from app.agent.errors import (
    agent_kind_mismatch,
    agent_node_not_found,
    agent_not_found,
    dsl_version_unsupported,
    graph_invalid,
)
from app.agent.schemas import DraftIssuesOut, DraftOut, IssueScope, NodeRefOut, NodeRefsOut
from app.agent.tables import AgentTable, AgentVersionTable
from app.agent.validation import (
    Issue,
    IssueCode,
    IssueEdge,
    make_issue,
    validate_draft,
    validate_for_publish,
)
from app.agent.validation.resources import ResourceChecker
from app.core.config import Settings
from app.core.etag import assert_if_match, compute_etag
from app.core.utils import utcnow
from app.iam.principal import Principal
from app.iam.resource_deps import AuthorizedResource

__all__ = [
    "build_draft_out",
    "checker_for",
    "draft_etag",
    "draft_issues",
    "get_draft",
    "kind_bounds",
    "limit_defaults",
    "node_refs",
    "parse_graph",
    "respond_with_draft",
    "save_draft",
    "save_rejections",
    "write_draft",
]

DRAFT_ETAG_PREFIX = "agent-draft"


def draft_etag(revision: int) -> str:
    """只由 revision 决定：保存过一次就变，前端拿它当 If-Match。"""
    return compute_etag(f"{DRAFT_ETAG_PREFIX}:{revision}")


def parse_graph(raw: Mapping[str, Any]) -> Graph:
    """库里、请求里、版本快照里的图：先经 migrate 升到当前版本，再交给 Graph 解析。"""
    try:
        migrated = migrate_graph(raw)
    except UnsupportedDslVersionError as exc:
        raise dsl_version_unsupported(exc.version) from exc
    return Graph.model_validate(migrated)


def limit_defaults(kind: AgentKind, settings: Settings) -> SnapshotLimits:
    """平台对这种智能体的默认上限（第 20 节）；图上没填的项用它。"""
    if kind == AgentKind.CHAT:
        return SnapshotLimits(
            max_node_executions=settings.runtime_chat_max_node_executions,
            timeout_seconds=settings.runtime_chat_timeout_seconds,
            max_run_tokens=settings.runtime_chat_max_run_tokens,
        )
    return SnapshotLimits(
        max_node_executions=settings.runtime_task_max_node_executions,
        timeout_seconds=settings.runtime_task_timeout_seconds,
        max_run_tokens=settings.runtime_task_max_run_tokens,
    )


def kind_bounds(kind: AgentKind, settings: Settings) -> LimitBounds:
    """草稿接口的 limit_bounds，也是校验图上 limits 用的范围：两处同一个值。"""
    defaults = limit_defaults(kind, settings)
    return limit_bounds(
        max_node_executions=defaults.max_node_executions,
        timeout_seconds=defaults.timeout_seconds,
        max_run_tokens=defaults.max_run_tokens,
    )


# ---------------------------------------------------------------- 保存时就拒绝的问题


def _size_issues(graph: Graph) -> list[Issue]:
    counts = {
        "nodes": (len(graph.nodes), MAX_NODES),
        "edges": (len(graph.edges), MAX_EDGES),
        "conversation_variables": (len(graph.conversation_variables), MAX_CONVERSATION_VARIABLES),
        "bytes": (len(graph.model_dump_json().encode("utf-8")), MAX_GRAPH_BYTES),
    }
    return [
        make_issue(IssueCode.GRAPH_TOO_LARGE, params={"item": item, "max": limit})
        for item, (count, limit) in counts.items()
        if count > limit
    ]


def _duplicate_node_issues(graph: Graph) -> list[Issue]:
    counts = Counter(node.id for node in graph.nodes)
    return [
        make_issue(IssueCode.NODE_ID_DUPLICATE, node_id=node_id, params={"node_id": node_id})
        for node_id, count in counts.items()
        if count > 1
    ]


def _duplicate_edge_issues(graph: Graph) -> list[Issue]:
    """同一组 (source, source_handle, target) 出现两次；edge 指向这条连线，前端好定位。"""
    counts = Counter((edge.source, edge.source_handle, edge.target) for edge in graph.edges)
    return [
        make_issue(
            IssueCode.EDGE_DUPLICATE,
            edge=IssueEdge(source=source, source_handle=handle, target=target),
        )
        for (source, handle, target), count in counts.items()
        if count > 1
    ]


def save_rejections(graph: Graph) -> list[Issue]:
    """保存草稿时就拒绝（400 GRAPH_INVALID）的问题，一次报全；它们不会出现在草稿的 issues 里。"""
    return [*_size_issues(graph), *_duplicate_node_issues(graph), *_duplicate_edge_issues(graph)]


# ---------------------------------------------------------------- 读写


def write_draft(row: AgentTable, graph: Graph, editor_id: str) -> None:
    """保存和覆盖草稿共用：revision 加 1，记下最后编辑人。"""
    row.draft = graph.model_dump(mode="json")
    row.draft_hash = graph_hash(graph)
    row.draft_revision += 1
    row.draft_updated_by = editor_id
    row.draft_updated_at = utcnow()


def checker_for(
    ctx: AgentContext, principal: Principal | None, *, agent_id: str
) -> ResourceChecker:
    """按 principal 的权限查 agent_id 这个智能体的资源；和请求用同一个会话、IAM 存储和解析器。

    工具绑定和 HTTP 凭据属于智能体，经 app.state 上的 toolhub 查（图里用到时才调）。
    """
    return ResourceChecker(
        ctx.session,
        principal=principal,
        grants=ctx.store,
        resources=ctx.resources,
        toolhub=ctx.toolhub,
        agent_id=agent_id,
    )


def build_draft_out(
    row: AgentTable,
    graph: Graph,
    *,
    issues: list[Issue],
    current: AgentVersionTable | None,
    bounds: LimitBounds,
) -> DraftOut:
    return DraftOut(
        graph=graph,
        revision=row.draft_revision,
        shape=graph_shape(graph),
        issues=issues,
        has_unpublished_changes=has_unpublished_changes(row, current),
        limit_bounds=bounds,
    )


async def respond_with_draft(ctx: AgentContext, row: AgentTable, graph: Graph) -> DraftOut:
    """读、存、覆盖草稿的响应：问题按保存的标准算，资源只查存在性。"""
    kind = AgentKind(row.kind)
    bounds = kind_bounds(kind, ctx.settings)
    checker = checker_for(ctx, ctx.principal, agent_id=str(row.id))
    issues = await validate_draft(graph, kind=kind, bounds=bounds, resources=checker)
    current = await current_version_of(ctx, row)
    return build_draft_out(row, graph, issues=issues, current=current, bounds=bounds)


async def _active_row(ctx: AgentContext, resource: AuthorizedResource) -> AgentTable:
    row = await repo.get_agent(ctx.session, agent_id_of(resource))
    if row is None:
        raise agent_not_found()
    return row


async def get_draft(ctx: AgentContext, resource: AuthorizedResource) -> DraftOut:
    row = await _active_row(ctx, resource)
    return await respond_with_draft(ctx, row, parse_graph(row.draft))


async def save_draft(
    ctx: AgentContext, resource: AuthorizedResource, graph: Graph, if_match: str | None
) -> DraftOut:
    """锁住智能体行再比 If-Match：两个同时保存的请求，后一个一定看到新的 revision。"""
    row = await lock_for_write(ctx, resource)
    assert_if_match(if_match, draft_etag(row.draft_revision))
    # 请求里的图按 v1 的结构解析过；dsl_version 还要过一遍升级链，不认识的在这里拒绝
    parsed = parse_graph(graph.model_dump(mode="json"))
    if parsed.kind != AgentKind(row.kind):
        raise agent_kind_mismatch()
    rejected = save_rejections(parsed)
    if rejected:
        raise graph_invalid(rejected)
    write_draft(row, parsed, ctx.principal.user_id)
    await ctx.session.flush()
    return await respond_with_draft(ctx, row, parsed)


async def node_refs(ctx: AgentContext, resource: AuthorizedResource, node_id: str) -> NodeRefsOut:
    """节点用到的变量（第 17 节「单节点试跑」）；节点不在草稿里时 404 AGENT_NODE_NOT_FOUND。"""
    row = await _active_row(ctx, resource)
    graph = parse_graph(row.draft)
    try:
        used = used_variables(graph, AgentKind(row.kind), node_id)
    except KeyError:
        raise agent_node_not_found() from None
    refs = [NodeRefOut(ref=item.dotted, type=item.type, source=item.source) for item in used]
    return NodeRefsOut(revision=row.draft_revision, refs=refs)


async def draft_issues(
    ctx: AgentContext, resource: AuthorizedResource, scope: IssueScope
) -> DraftIssuesOut:
    """scope=publish 按发布的标准检查（含当前登录人的使用权），不改数据。"""
    row = await _active_row(ctx, resource)
    graph = parse_graph(row.draft)
    kind = AgentKind(row.kind)
    bounds = kind_bounds(kind, ctx.settings)
    checker = checker_for(ctx, ctx.principal, agent_id=str(row.id))
    validate = validate_for_publish if scope == IssueScope.PUBLISH else validate_draft
    issues = await validate(graph, kind=kind, bounds=bounds, resources=checker)
    return DraftIssuesOut(revision=row.draft_revision, issues=issues)
