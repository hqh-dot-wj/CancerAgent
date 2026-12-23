"""运行详情、事件流、步骤、产出文件、取消（agent-v1.md 第 6.2、8 节；store-v1.md 10.5）。

路径相对 /api/admin/v1。能看的人：发起人，或对智能体有 logs；
别人一律 404，不区分「不存在」和「无权」。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, Response
from fastapi.responses import StreamingResponse

from app.iam.deps import PrincipalDep
from app.runtime import files, repo, service, snapshots, sse, views
from app.runtime.api.context import FileLinksDep, RunsContextDep, RuntimeDep, visible_run
from app.runtime.engine.events import RunEvent
from app.runtime.enums import TERMINAL_RUN_STATUSES, RunStatus
from app.runtime.errors import run_step_not_found
from app.runtime.schemas import (
    RunFileLinkOut,
    RunOut,
    RunStepDetailOut,
    RunStepOut,
    RunVariablesOut,
)

router = APIRouter()


class EventStreamResponse(StreamingResponse):
    """text/event-stream；OpenAPI 里 200 的 schema 声明为 RunEvent（第 6.2 节）。"""

    media_type = "text/event-stream"


@router.get("/runs/{run_id}", response_model=RunOut)
async def get_run_endpoint(run_id: str, *, principal: PrincipalDep, ctx: RunsContextDep) -> RunOut:
    return views.run_out(await visible_run(ctx, run_id))


@router.get(
    "/runs/{run_id}/events",
    response_class=EventStreamResponse,
    responses={
        HTTPStatus.OK.value: {"model": RunEvent, "description": "事件流，每条含 id、event、data"}
    },
)
async def run_events_endpoint(
    run_id: str,
    *,
    principal: PrincipalDep,
    last_event_id_header: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    last_event_id: Annotated[str | None, Query(description="给不能设请求头的客户端用")] = None,
    request: Request,
    ctx: RunsContextDep,
    runtime: RuntimeDep,
) -> EventStreamResponse:
    """每 15 秒一行 `: ping`；收到 run.end 或 run.error 后关闭。

    流过期时按库里的结果合成终态事件。
    """
    row = await visible_run(ctx, run_id)
    deps = runtime.deps
    source = sse.run_event_source(
        deps.events,
        deps.session_factory,
        row.id,
        disconnected=request.is_disconnected,
        block_ms=sse.read_block_ms(deps.settings),
    )
    cursor = sse.resolve_last_event_id(last_event_id_header, last_event_id)
    frames = sse.stream_frames(source, last_event_id=cursor)
    return EventStreamResponse(frames, headers=dict(sse.SSE_HEADERS))


@router.get("/runs/{run_id}/steps", response_model=list[RunStepOut])
async def list_steps_endpoint(
    run_id: str, *, principal: PrincipalDep, ctx: RunsContextDep
) -> list[RunStepOut]:
    """全部步骤，按开始时间排序。"""
    row = await visible_run(ctx, run_id)
    steps = await repo.list_steps(ctx.session, row.id)
    return [views.step_out(step) for step in steps]


@router.get("/runs/{run_id}/steps/{step_id}", response_model=RunStepDetailOut)
async def get_step_endpoint(
    run_id: str, step_id: str, *, principal: PrincipalDep, ctx: RunsContextDep
) -> RunStepDetailOut:
    row = await visible_run(ctx, run_id)
    parsed = repo.parse_uuid(step_id)
    step = await repo.get_step(ctx.session, row.id, parsed) if parsed is not None else None
    if step is None:
        raise run_step_not_found()
    return views.step_detail_out(step)


@router.get("/runs/{run_id}/files/{file_id}", response_model=RunFileLinkOut)
async def get_run_file_endpoint(
    run_id: str,
    file_id: str,
    *,
    principal: PrincipalDep,
    ctx: RunsContextDep,
    links: FileLinksDep,
) -> RunFileLinkOut:
    """产出文件的下载地址；子运行的文件从父运行也能下。过了保留期返回 410。"""
    row = await visible_run(ctx, run_id)
    return await files.download_link(ctx.session, row.id, file_id, links=links)


@router.get("/runs/{run_id}/variables", response_model=RunVariablesOut)
async def get_variables_endpoint(
    run_id: str, *, principal: PrincipalDep, ctx: RunsContextDep
) -> RunVariablesOut:
    """变量池的预览：运行结束或暂停时存下，之前各组为空。"""
    # 类型按这次运行的快照推导：调试运行取 state.snapshot，正式运行取它的版本
    row = await visible_run(ctx, run_id)
    return views.variables_out(row, await snapshots.run_snapshot(ctx.session, row))


@router.post("/runs/{run_id}/cancel", status_code=HTTPStatus.ACCEPTED, response_class=Response)
async def cancel_run_endpoint(
    run_id: str, *, principal: PrincipalDep, ctx: RunsContextDep, runtime: RuntimeDep
) -> Response:
    """发起人，或对智能体有 logs。"""
    # 已经结束的运行什么也不做，同样返回 202：取消和运行结束可能同时发生
    row = await visible_run(ctx, run_id)
    if RunStatus(row.status) not in TERMINAL_RUN_STATUSES:
        await service.cancel_run(runtime, row.id)
    return Response(status_code=HTTPStatus.ACCEPTED)
