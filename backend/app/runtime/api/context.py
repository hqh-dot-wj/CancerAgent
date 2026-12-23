"""运行接口共用的依赖：请求会话与 IAM、api 进程的运行时，以及「这次运行谁能看」（第 8 节）。

能看的人：发起人，或对智能体有 logs。别人一律 404 RUN_NOT_FOUND，不区分不存在和无权，
也不记拒绝审计（记了就等于告诉别人这个 id 存在）。
"""

from __future__ import annotations

from dataclasses import dataclass
from http import HTTPStatus
from typing import Annotated, Protocol

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.service import AccessScope
from app.core.errors import AppError
from app.iam.deps import DbSessionDep, IamStoreDep, PrincipalDep
from app.iam.permissions import ResourceType
from app.iam.ports import IamStore
from app.iam.principal import Principal
from app.iam.resource_deps import batch_allowed_actions
from app.iam.resources import BoundResources, BoundResourcesDep
from app.runtime import repo
from app.runtime.deps import ApiRuntime
from app.runtime.errors import run_not_found
from app.runtime.tables import RunTable

__all__ = [
    "LOGS_ACTION",
    "FileLinks",
    "FileLinksDep",
    "RunsContext",
    "RunsContextDep",
    "RuntimeDep",
    "api_runtime",
    "file_links",
    "runtime_uninitialized",
    "visible_run",
]

LOGS_ACTION = "logs"


@dataclass(frozen=True, slots=True)
class RunsContext:
    session: AsyncSession
    principal: Principal
    store: IamStore
    resources: BoundResources

    def scope(self) -> AccessScope:
        """按当前登录人的权限查资源（调试时编译临时快照用）。"""
        return AccessScope(principal=self.principal, grants=self.store, resources=self.resources)


async def runs_context(
    session: DbSessionDep,
    principal: PrincipalDep,
    store: IamStoreDep,
    resources: BoundResourcesDep,
) -> RunsContext:
    return RunsContext(session=session, principal=principal, store=store, resources=resources)


RunsContextDep = Annotated[RunsContext, Depends(runs_context)]


def runtime_uninitialized() -> AppError:
    return AppError(
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        code="RUNTIME_UNINITIALIZED",
        title="运行时尚未完成初始化",
        detail="app.state.runtime 未装配",
    )


def api_runtime(request: Request) -> ApiRuntime:
    """lifespan 里由 install_api_runtime 挂到 app.state.runtime。"""
    runtime = getattr(request.app.state, "runtime", None)
    if not isinstance(runtime, ApiRuntime):
        raise runtime_uninitialized()
    return runtime


RuntimeDep = Annotated[ApiRuntime, Depends(api_runtime)]


class FileLinks(Protocol):
    """给产出文件签下载地址；S3StorageClient 满足它。"""

    def presign_get_url(
        self, key: str, *, expires_in: int | None = None, filename: str | None = None
    ) -> str: ...


def file_links(request: Request) -> FileLinks:
    """lifespan 里挂到 app.state.storage 的对象存储客户端。"""
    storage: FileLinks | None = getattr(request.app.state, "storage", None)
    if storage is None:
        raise AppError(
            status_code=HTTPStatus.SERVICE_UNAVAILABLE,
            code="STORAGE_UNINITIALIZED",
            title="对象存储尚未完成初始化",
            detail="app.state.storage 未装配",
        )
    return storage


FileLinksDep = Annotated[FileLinks, Depends(file_links)]


async def _may_view(ctx: RunsContext, row: RunTable) -> bool:
    if row.created_by == ctx.principal.user_id:
        return True
    resolver = ctx.resources.resolver(ResourceType.AGENT)
    ref = await resolver.get_resource(str(row.agent_id)) if resolver is not None else None
    if ref is None:
        return False
    actions = await batch_allowed_actions(ctx.principal, ctx.store, [ref])
    return LOGS_ACTION in actions.get(ref.resource_id, frozenset())


async def visible_run(ctx: RunsContext, run_id: str) -> RunTable:
    """run_id 不是合法 UUID 也是 404。"""
    parsed = repo.parse_uuid(run_id)
    row = await repo.get_run(ctx.session, parsed) if parsed is not None else None
    if row is None or not await _may_view(ctx, row):
        raise run_not_found()
    return row
