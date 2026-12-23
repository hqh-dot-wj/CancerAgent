"""发布、回滚、覆盖草稿、版本列表与详情（docs/design/agent-v1.md 第 12.3–12.5、19 节）。

编译快照的 compile_snapshot 发布和调试运行共用：调试只是不写 agent_version。

- 发布、回滚、覆盖草稿都先锁住智能体行（FOR NO KEY UPDATE），发布的版本号取已有最大值加 1；
- current_version_id 的外键到提交时才检查：切换之前先确认版本属于这个智能体；
- 回滚只切换当前版本、不动草稿；按目标版本发布人的权限查一遍资源，不通过就拒绝。
  子流程、智能体工具按目标版本快照里锁定的版本核对（M2.4）；
- 发布、回滚被 GRAPH_INVALID 拒绝时记失败审计：拒绝里有权限类的问题。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.agent import repo
from app.agent.agents_service import (
    AgentContext,
    agent_event,
    agent_id_of,
    agent_out,
    agent_ref,
    current_version_of,
    lock_for_write,
    principal_brief,
    record_agent_event,
    reject,
    user_briefs,
)
from app.agent.drafts import (
    checker_for,
    draft_etag,
    kind_bounds,
    limit_defaults,
    parse_graph,
    respond_with_draft,
    write_draft,
)
from app.agent.dsl import (
    DSL_VERSION,
    Graph,
    Snapshot,
    SnapshotLimits,
    SnapshotResources,
    UnsupportedDslVersionError,
    graph_hash,
    graph_shape,
)
from app.agent.dsl.snapshot import load_snapshot, snapshot_harness
from app.agent.enums import AgentKind
from app.agent.errors import (
    agent_not_found,
    agent_not_published,
    agent_version_not_found,
    dsl_version_unsupported,
    graph_invalid,
)
from app.agent.repo import version_cursor
from app.agent.schemas import (
    AgentOut,
    AgentVersionDetailOut,
    AgentVersionOut,
    DraftOut,
    PublishIn,
    RollbackIn,
)
from app.agent.tables import AgentTable, AgentVersionTable
from app.agent.validation import Issue, has_errors, validate_for_publish
from app.agent.validation.call_sites import graph_call_sites
from app.agent.validation.resources import ResourceChecker
from app.agent.validation.tool_uses import graph_tool_uses
from app.core.config import Settings
from app.core.errors import AppError
from app.core.etag import assert_if_match
from app.core.pagination import CursorPage
from app.core.utils import utcnow, uuid7
from app.iam.principal import StorePrincipalLoader
from app.iam.resource_deps import AuthorizedResource
from app.iam.schemas.common import UserBrief

__all__ = [
    "compile_snapshot",
    "get_version_detail",
    "list_versions",
    "merge_limits",
    "parse_snapshot",
    "publish",
    "restore_draft",
    "rollback",
    "version_out",
]

GRAPH_INVALID = "GRAPH_INVALID"


# ---------------------------------------------------------------- 快照


def _pick(value: int | None, default: int) -> int:
    return default if value is None else value


def merge_limits(graph: Graph, defaults: SnapshotLimits) -> SnapshotLimits:
    """图上填了的用图上的，没填的用平台默认值（范围由结构校验按 limit_bounds 查过）。"""
    limits = graph.limits
    return SnapshotLimits(
        max_node_executions=_pick(limits.max_node_executions, defaults.max_node_executions),
        timeout_seconds=_pick(limits.timeout_seconds, defaults.timeout_seconds),
        max_run_tokens=_pick(limits.max_run_tokens, defaults.max_run_tokens),
    )


async def compile_snapshot(
    graph: Graph,
    *,
    kind: AgentKind,
    settings: Settings,
    checker: ResourceChecker,
    published_by: str,
) -> Snapshot:
    """按发布的标准校验（checker 持有按谁的权限查），有 error 级问题抛 graph_invalid(issues)。

    bindings 只在图里用到工具绑定时才编（第 12.3 节），用的是校验时取过的操作描述；
    subflows 只在图里有子流程节点、智能体工具时才编（第 28.4 节），锁定的是校验时取到的
    目标当前版本。调试运行也走这里，所以调试开始时就锁定了目标当时的当前版本。
    """
    bounds = kind_bounds(kind, settings)
    issues = await validate_for_publish(graph, kind=kind, bounds=bounds, resources=checker)
    if has_errors(issues):
        raise graph_invalid(issues)
    uses_tools = bool(graph_tool_uses(graph).bindings)
    calls = bool(graph_call_sites(graph))
    return Snapshot(
        dsl_version=DSL_VERSION,
        kind=kind,
        graph=graph,
        harness=snapshot_harness(graph),
        limits=merge_limits(graph, limit_defaults(kind, settings)),
        bindings=await checker.snapshot_bindings(graph) if uses_tools else {},
        subflows=await checker.snapshot_subflows(graph) if calls else {},
        resources=await checker.snapshot_resources(graph),
        published_by=published_by,
    )


def parse_snapshot(raw: Mapping[str, Any]) -> Snapshot:
    """版本里存的快照：graph 先经 migrate 升到当前版本（第 12.5 节）；版本不认识抛 400。"""
    try:
        return load_snapshot(raw)
    except UnsupportedDslVersionError as exc:
        raise dsl_version_unsupported(exc.version) from exc


def _resource_count(resources: SnapshotResources) -> int:
    lists = (
        resources.models,
        resources.routes,
        resources.knowledge_bases,
        resources.bindings,
        resources.http_credentials,
        resources.agents,
    )
    return sum(len(items) for items in lists)


# ---------------------------------------------------------------- 接口模型


def _version_fields(
    version: AgentVersionTable, *, current_id: object, publisher: UserBrief | None
) -> dict[str, Any]:
    return {
        "id": str(version.id),
        "version": version.version,
        "note": version.note,
        "graph_hash": version.graph_hash,
        "published_by": publisher,
        "published_at": version.published_at,
        "is_current": version.id == current_id,
    }


def version_out(
    version: AgentVersionTable, *, current_id: object, publisher: UserBrief | None
) -> AgentVersionOut:
    return AgentVersionOut(**_version_fields(version, current_id=current_id, publisher=publisher))


async def _active_row(ctx: AgentContext, resource: AuthorizedResource) -> AgentTable:
    row = await repo.get_agent(ctx.session, agent_id_of(resource))
    if row is None:
        raise agent_not_found()
    return row


async def _version_of(ctx: AgentContext, row: AgentTable, raw_id: str) -> AgentVersionTable:
    """别的智能体的版本、不是合法 UUID 的 id，都按不存在处理。"""
    version_id = repo.parse_uuid(raw_id)
    version = (
        None if version_id is None else await repo.get_version(ctx.session, row.id, version_id)
    )
    if version is None:
        raise agent_version_not_found()
    return version


async def _audited(
    ctx: AgentContext, row: AgentTable, error: AppError, *, action: str, summary: dict[str, Any]
) -> AppError:
    """GRAPH_INVALID 记一条失败审计，摘要里只有问题数和问题码；其余错误原样交回。"""
    if error.code != GRAPH_INVALID:
        return error
    issues = list(error.extensions.get("issues", []))
    codes = sorted({str(item.get("code")) for item in issues})
    detail = {**summary, "issue_count": len(issues), "codes": codes}
    return await reject(ctx, error, agent_event(ctx, action, agent_ref(row), detail))


# ---------------------------------------------------------------- 发布、回滚、覆盖草稿


async def publish(
    ctx: AgentContext, resource: AuthorizedResource, data: PublishIn, if_match: str | None
) -> AgentVersionOut:
    """没有改动也能发布：发布人失去权限后，换一个有权限的人重新发布同一张图。"""
    row = await lock_for_write(ctx, resource)
    assert_if_match(if_match, draft_etag(row.draft_revision))
    principal = ctx.principal
    try:
        snapshot = await compile_snapshot(
            parse_graph(row.draft),
            kind=AgentKind(row.kind),
            settings=ctx.settings,
            checker=checker_for(ctx, principal, agent_id=str(row.id)),
            published_by=principal.user_id,
        )
    except AppError as exc:
        summary = {"note": data.note}
        raise await _audited(ctx, row, exc, action="agent.publish", summary=summary) from None
    version = AgentVersionTable(
        id=uuid7(),
        agent_id=row.id,
        version=await repo.get_max_version(ctx.session, row.id) + 1,
        snapshot=snapshot.model_dump(mode="json"),
        graph_hash=graph_hash(snapshot.graph),
        note=data.note,
        published_by=principal.user_id,
        published_at=utcnow(),
    )
    await repo.add_version(ctx.session, version)
    row.current_version_id = version.id
    await ctx.session.flush()
    published = {
        "version": version.version,
        "note": version.note,
        "graph_hash": version.graph_hash,
        "resource_count": _resource_count(snapshot.resources),
    }
    await record_agent_event(ctx, "agent.publish", agent_ref(row), published)
    return version_out(version, current_id=version.id, publisher=principal_brief(principal))


async def _rollback_issues(ctx: AgentContext, target: AgentVersionTable) -> list[Issue]:
    """按目标版本发布人的权限查它的图里的资源，问题指向目标版本的图。

    发布人已停用、已删除时什么都不能用：每个资源都报没有使用权。子流程、智能体工具按
    快照里锁定的版本核对：回滚以后跑的就是那些版本。
    """
    snapshot = parse_snapshot(target.snapshot)
    publisher = await StorePrincipalLoader(ctx.store).load_principal(target.published_by)
    checker = checker_for(ctx, publisher, agent_id=str(target.agent_id))
    return await checker.check_version(snapshot)


async def rollback(ctx: AgentContext, resource: AuthorizedResource, data: RollbackIn) -> AgentOut:
    """回滚到当前版本本身什么都不做，不记审计。"""
    row = await lock_for_write(ctx, resource)
    if row.current_version_id is None:
        raise agent_not_published()
    target = await _version_of(ctx, row, data.version_id)
    current = await current_version_of(ctx, row)
    editors = await user_briefs(ctx.store, [row.draft_updated_by])
    if target.id != row.current_version_id:
        summary = {
            "from_version": current.version if current is not None else None,
            "to_version": target.version,
        }
        issues = await _rollback_issues(ctx, target)
        if has_errors(issues):
            error = graph_invalid(issues)
            raise await _audited(ctx, row, error, action="agent.rollback", summary=summary)
        row.current_version_id = target.id
        await ctx.session.flush()
        await record_agent_event(ctx, "agent.rollback", agent_ref(row), summary)
    return agent_out(row, target, resource.actions, editors.get(row.draft_updated_by))


async def restore_draft(
    ctx: AgentContext, resource: AuthorizedResource, version_id: str, if_match: str | None
) -> DraftOut:
    """用历史版本的图覆盖草稿，revision 加 1；当前版本不变。"""
    row = await lock_for_write(ctx, resource)
    assert_if_match(if_match, draft_etag(row.draft_revision))
    version = await _version_of(ctx, row, version_id)
    graph = parse_snapshot(version.snapshot).graph
    write_draft(row, graph, ctx.principal.user_id)
    await ctx.session.flush()
    await record_agent_event(
        ctx, "agent.draft.restore", agent_ref(row), {"version": version.version}
    )
    return await respond_with_draft(ctx, row, graph)


# ---------------------------------------------------------------- 版本列表与详情


async def list_versions(
    ctx: AgentContext, resource: AuthorizedResource, *, cursor: str | None, limit: int
) -> CursorPage[AgentVersionOut]:
    row = await _active_row(ctx, resource)
    page = await repo.list_versions(ctx.session, row.id, cursor=cursor, limit=limit)
    publishers = await user_briefs(ctx.store, [version.published_by for version in page.rows])
    items = [
        version_out(
            version,
            current_id=row.current_version_id,
            publisher=publishers.get(version.published_by),
        )
        for version in page.rows
    ]
    return page.to_page(items, version_cursor)


async def get_version_detail(
    ctx: AgentContext, resource: AuthorizedResource, version_id: str
) -> AgentVersionDetailOut:
    """只读查看和对比用：graph 已经过 migrate 升级。"""
    row = await _active_row(ctx, resource)
    version = await _version_of(ctx, row, version_id)
    graph = parse_snapshot(version.snapshot).graph
    publishers = await user_briefs(ctx.store, [version.published_by])
    fields = _version_fields(
        version,
        current_id=row.current_version_id,
        publisher=publishers.get(version.published_by),
    )
    return AgentVersionDetailOut(**fields, graph=graph, shape=graph_shape(graph))
