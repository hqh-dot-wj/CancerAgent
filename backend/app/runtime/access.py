"""运行时复查（docs/design/agent-v1.md 第 13.4 节；toolhub-v1.md 第 8.3、11 节）。

每次运行开始时，引擎调 engine.AccessCheck：按快照的 resources，用快照发布人（调试运行是调试人）
的权限，经 app.agent.service.check_snapshot_resources 再查一遍。有一项不通过，运行就直接失败：

- 资源被删除、移除、吊销，或发布人失去权限、已停用或删除：REPUBLISH_REQUIRED；
- 模型停用：MODEL_UNAVAILABLE；
- 工具停用、操作待复核或被停用、绑定还没配凭据：TOOL_UNAVAILABLE（处理后立即恢复，不用重新发布）；
- HTTP 请求的地址不再被出网策略允许：HTTP_TARGET_NOT_ALLOWED。

智能体节点用到的操作返回 TOOL_OPERATION_NOT_FOUND 的，是搭建者已经从绑定里去掉的，不算失败。
M2.1 不缓存复查结果。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import service as agent_service
from app.agent.dsl import NodeType, Snapshot
from app.agent.validation.report import Issue, IssueCode, IssueLevel
from app.iam.ports import IamStore
from app.iam.principal import StorePrincipalLoader
from app.iam.repo import SqlAlchemyIamStore
from app.iam.resources import ResourceRegistry
from app.runtime.engine import AccessCheck
from app.runtime.engine.context import NodeError
from app.runtime.enums import RunErrorCode

__all__ = [
    "check_snapshot_access",
    "make_access_check",
    "run_error_for",
    "snapshot_access_error",
]

IamStoreFactory = Callable[[AsyncSession], IamStore]

_REPUBLISH = RunErrorCode.REPUBLISH_REQUIRED
_TOOL_UNAVAILABLE = RunErrorCode.TOOL_UNAVAILABLE
_MODEL_UNAVAILABLE = RunErrorCode.MODEL_UNAVAILABLE
_HTTP_TARGET = RunErrorCode.HTTP_TARGET_NOT_ALLOWED
# HTTP 请求节点（M2.3）的凭据被删要重新发布；工具绑定缺凭据补上就能恢复
HTTP_REQUEST_NODE = "http_request"

# 有专门运行错误码的问题；其余 error 级问题都是删除、移除、吊销或失去权限，要重新发布
_SPECIFIC: Mapping[IssueCode, RunErrorCode] = MappingProxyType(
    {
        IssueCode.MODEL_DISABLED: _MODEL_UNAVAILABLE,
        IssueCode.TOOL_DISABLED: _TOOL_UNAVAILABLE,
        IssueCode.TOOL_OPERATION_PENDING_REVIEW: _TOOL_UNAVAILABLE,
        IssueCode.HTTP_TARGET_NOT_ALLOWED: _HTTP_TARGET,
    }
)
# 有几项不通过时报哪一个：需要的处理越重越靠前，重试救不回来的不能报成「可以重试」
_PRECEDENCE = (_REPUBLISH, _HTTP_TARGET, _TOOL_UNAVAILABLE, _MODEL_UNAVAILABLE)


def run_error_for(issue: Issue, node_types: Mapping[str, str]) -> RunErrorCode | None:
    """一个问题对应的运行错误码；不影响运行（warning、搭建者已去掉的操作）时返回 None。"""
    if issue.level != IssueLevel.ERROR:
        return None
    node_type = node_types.get(issue.node_id or "")
    if issue.code == IssueCode.TOOL_OPERATION_NOT_FOUND and node_type == NodeType.AGENT:
        return None
    if issue.code == IssueCode.CREDENTIAL_NOT_FOUND:
        return _REPUBLISH if node_type == HTTP_REQUEST_NODE else _TOOL_UNAVAILABLE
    return _SPECIFIC.get(issue.code, _REPUBLISH)


def _describe(issue: Issue, extra: int) -> str:
    where = f"（节点 {issue.node_id}）" if issue.node_id else ""
    more = f"，另有 {extra} 项问题" if extra else ""
    return f"运行前复查未通过：{issue.message}{where}{more}"


def snapshot_access_error(issues: Sequence[Issue], snapshot: Snapshot) -> NodeError | None:
    """把 check_snapshot_resources 的问题换成一个运行错误；message 写明是哪个资源。"""
    node_types: dict[str, str] = {node.id: node.type for node in snapshot.graph.nodes}
    failing = [
        (code, issue) for issue in issues if (code := run_error_for(issue, node_types)) is not None
    ]
    if not failing:
        return None
    code = min((item[0] for item in failing), key=_PRECEDENCE.index)
    first = next(issue for item_code, issue in failing if item_code == code)
    return NodeError(code, _describe(first, len(failing) - 1))


async def check_snapshot_access(
    session: AsyncSession,
    snapshot: Snapshot,
    *,
    resources: ResourceRegistry,
    store_factory: IamStoreFactory,
) -> NodeError | None:
    """发布人的 Principal 用 StorePrincipalLoader 按库里的现状构造：角色、部门的调整立即生效。"""
    store = store_factory(session)
    principal = await StorePrincipalLoader(store).load_principal(snapshot.published_by)
    if principal is None:
        message = f"发布人（{snapshot.published_by}）已停用或已删除，需要重新发布"
        return NodeError(_REPUBLISH, message)
    scope = agent_service.AccessScope(
        principal=principal, grants=store, resources=resources.bind(session)
    )
    issues = await agent_service.check_snapshot_resources(session, scope, snapshot)
    return snapshot_access_error(issues, snapshot)


def make_access_check(
    resources: ResourceRegistry, store_factory: IamStoreFactory = SqlAlchemyIamStore
) -> AccessCheck:
    """装配 engine.AccessCheck。resources 要和 app.state.iam_resources 登记同一批解析器。"""

    async def access_check(session: AsyncSession, snapshot: Snapshot) -> NodeError | None:
        return await check_snapshot_access(
            session, snapshot, resources=resources, store_factory=store_factory
        )

    return access_check
