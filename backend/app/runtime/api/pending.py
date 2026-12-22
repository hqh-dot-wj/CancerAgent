"""处理待处理项：工具确认、人工输入（docs/design/agent-v1.md 第 5.3、8、14.7 节，M2.3）。

路径相对 /api/admin/v1。看不到这次运行的一律 404；能看到但不是发起人的 403（只有发起人能处理）。
运行不在暂停时 409 RUN_NOT_PAUSED，已结束 409 RUN_ALREADY_ENDED，
待处理项不在了、已过截止时间 409 PENDING_ITEM_NOT_FOUND；另一个请求正在处理同一次运行时
409 RESOURCE_LOCKED，稍后重试。逻辑在 runtime/pending.py。
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Request

from app.core.audit import AuditSink
from app.core.locking import DistributedLockManager
from app.iam.deps import AuditSinkDep
from app.runtime import pending
from app.runtime.api.context import RunsContext, RunsContextDep, RuntimeDep, visible_run
from app.runtime.deps import ApiRuntime
from app.runtime.schemas import ConfirmationsIn, HumanInputProblem, HumanInputSubmitIn, PendingOut

router = APIRouter()


def _submitter(
    request: Request, ctx: RunsContext, runtime: ApiRuntime, audit: AuditSink
) -> pending.Submitter:
    """锁用 api 进程的 Redis（lifespan 挂在 app.state.redis）。"""
    return pending.Submitter(
        request=request,
        session=ctx.session,
        principal=ctx.principal,
        audit=audit,
        resources=ctx.resources,
        locks=DistributedLockManager(request.app.state.redis.client),
        runtime=runtime,
    )


@router.post("/runs/{run_id}/confirmations", response_model=PendingOut)
async def submit_confirmations_endpoint(
    request: Request,
    run_id: str,
    body: ConfirmationsIn,
    *,
    ctx: RunsContextDep,
    runtime: RuntimeDep,
    audit: AuditSinkDep,
) -> PendingOut:
    """发起人确认或拒绝工具调用；返回剩下的待处理项，为空表示运行已恢复。"""
    row = await visible_run(ctx, run_id)
    sub = _submitter(request, ctx, runtime, audit)
    return PendingOut(pending=await pending.submit_confirmations(sub, row, body))


@router.post(
    "/runs/{run_id}/human-inputs",
    response_model=PendingOut,
    responses={
        HTTPStatus.BAD_REQUEST: {
            "model": HumanInputProblem,
            "description": "按钮不在表单上，或填写的值不符合表单字段",
        }
    },
)
async def submit_human_input_endpoint(
    request: Request,
    run_id: str,
    body: HumanInputSubmitIn,
    *,
    ctx: RunsContextDep,
    runtime: RuntimeDep,
    audit: AuditSinkDep,
) -> PendingOut:
    """发起人提交人工输入；返回剩下的待处理项，为空表示运行已恢复。"""
    row = await visible_run(ctx, run_id)
    sub = _submitter(request, ctx, runtime, audit)
    return PendingOut(pending=await pending.submit_human_input(sub, row, body))
