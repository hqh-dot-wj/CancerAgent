"""评测集与评测作业接口（K3，docs/design/knowledge-v1.md 第 8.5、11.4 节）。

路径相对 /api/admin/v1/knowledge-bases。列表、详情要求 view，增删改和提交评测要求 edit。
合成评测题选的模型、评测作业自选的重排和改写模型还要有「使用」（agent-v1.md 第 18.6 节），
否则 403 PERMISSION_DENIED；评测作业不自选时用库上配的，不查。
守卫自己从 request.path_params 取 kb_id，路由函数仍声明这个路径参数，OpenAPI 才会列出它。
"""

from __future__ import annotations

import uuid
from http import HTTPStatus
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Path, Query

from app.core.errors import ProblemDetail
from app.core.pagination import CursorPage
from app.iam.deps import AuditSinkDep, DbSessionDep, PrincipalDep
from app.iam.permissions import ResourceType
from app.iam.resource_deps import AuthorizedResource, require_resource
from app.knowledge import eval_service, eval_synthesize
from app.knowledge.deps import ModelHubPortDep, TaskQueueDep
from app.knowledge.eval_service import EvalContext
from app.knowledge.model_access import ModelAccessDep
from app.knowledge.schemas.eval import (
    EvalCaseIn,
    EvalCaseOut,
    EvalRunBriefOut,
    EvalRunIn,
    EvalRunOut,
)
from app.knowledge.schemas.eval_v2 import (
    EvalCasesBatchIn,
    EvalSynthesizeIn,
    EvalSynthesizeOut,
)

router = APIRouter()

ID_MAX_LENGTH = 64
DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100
EVAL_RUNS_PATH = "/{kb_id}/eval-runs"

view_guard = require_resource(ResourceType.KNOWLEDGE_BASE, "kb_id", "view")
edit_guard = require_resource(ResourceType.KNOWLEDGE_BASE, "kb_id", "edit")

ViewableDep = Annotated[AuthorizedResource, Depends(view_guard)]
EditableDep = Annotated[AuthorizedResource, Depends(edit_guard)]
KbIdPath = Annotated[str, Path(max_length=ID_MAX_LENGTH)]
CaseIdPath = Annotated[str, Path(max_length=ID_MAX_LENGTH)]
RunIdPath = Annotated[str, Path(max_length=ID_MAX_LENGTH)]

_CONFLICT: dict[int | str, dict[str, Any]] = {
    HTTPStatus.CONFLICT: {"model": ProblemDetail, "description": "当前状态不允许提交评测"}
}


async def edit_context(
    kb: EditableDep, *, principal: PrincipalDep, session: DbSessionDep, audit: AuditSinkDep
) -> EvalContext:
    """先过 edit 守卫，再装配；登录人、会话、审计与守卫共用同一请求内的缓存。"""
    return EvalContext(session=session, audit=audit, principal=principal, kb=kb.ref)


EditContextDep = Annotated[EvalContext, Depends(edit_context)]


@router.get("/{kb_id}/eval-cases", response_model=CursorPage[EvalCaseOut])
async def list_eval_cases_endpoint(
    kb_id: KbIdPath,
    *,
    kb: ViewableDep,
    session: DbSessionDep,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> CursorPage[EvalCaseOut]:
    """按创建时间倒序；stale_paragraph_ids 是已经失效的期望段落。"""
    kb_uuid = uuid.UUID(kb.ref.resource_id)
    return await eval_service.list_eval_cases(session, kb_uuid, cursor=cursor, limit=limit)


@router.post("/{kb_id}/eval-cases", response_model=EvalCaseOut, status_code=HTTPStatus.CREATED)
async def create_eval_case_endpoint(
    kb_id: KbIdPath, data: EvalCaseIn, *, ctx: EditContextDep
) -> EvalCaseOut:
    return await eval_service.create_eval_case(ctx, data)


@router.post(
    "/{kb_id}/eval-cases/batch", response_model=list[EvalCaseOut], status_code=HTTPStatus.CREATED
)
async def batch_create_eval_cases_endpoint(
    kb_id: KbIdPath, data: EvalCasesBatchIn, *, ctx: EditContextDep
) -> list[EvalCaseOut]:
    return await eval_synthesize.batch_create_eval_cases(ctx, data.cases)


@router.post("/{kb_id}/eval-cases/synthesize", response_model=EvalSynthesizeOut)
async def synthesize_eval_cases_endpoint(
    kb_id: KbIdPath,
    data: EvalSynthesizeIn,
    *,
    kb: EditableDep,
    principal: PrincipalDep,
    session: DbSessionDep,
    model_hub: ModelHubPortDep,
    access: ModelAccessDep,
) -> EvalSynthesizeOut:
    await access.ensure_usable([data.model_or_route])
    kb_uuid = uuid.UUID(kb.ref.resource_id)
    return await eval_synthesize.synthesize_eval_candidates(
        session, model_hub, kb_id=kb_uuid, user_id=principal.user_id, data=data
    )


@router.put("/{kb_id}/eval-cases/{case_id}", response_model=EvalCaseOut)
async def update_eval_case_endpoint(
    kb_id: KbIdPath, case_id: CaseIdPath, data: EvalCaseIn, *, ctx: EditContextDep
) -> EvalCaseOut:
    return await eval_service.update_eval_case(ctx, case_id, data)


@router.delete("/{kb_id}/eval-cases/{case_id}", status_code=HTTPStatus.NO_CONTENT)
async def delete_eval_case_endpoint(
    kb_id: KbIdPath, case_id: CaseIdPath, *, ctx: EditContextDep
) -> None:
    await eval_service.delete_eval_case(ctx, case_id)


@router.post(
    EVAL_RUNS_PATH,
    response_model=EvalRunOut,
    status_code=HTTPStatus.ACCEPTED,
    responses=_CONFLICT,
)
async def run_evaluation_endpoint(
    kb_id: KbIdPath,
    *,
    ctx: EditContextDep,
    queue: TaskQueueDep,
    access: ModelAccessDep,
    data: Annotated[EvalRunIn | None, Body()] = None,
) -> EvalRunOut:
    """提交评测作业，后台执行；成功后报告写进作业和知识库的 last_eval。"""
    options = data.options if data is not None else None
    await access.ensure_options_usable(options)
    return await eval_service.submit_eval_run(ctx, options, queue=queue)


@router.get(EVAL_RUNS_PATH, response_model=CursorPage[EvalRunBriefOut])
async def list_eval_runs_endpoint(
    kb_id: KbIdPath,
    *,
    kb: ViewableDep,
    session: DbSessionDep,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> CursorPage[EvalRunBriefOut]:
    """按提交时间倒序。"""
    kb_uuid = uuid.UUID(kb.ref.resource_id)
    return await eval_service.list_eval_runs(session, kb_uuid, cursor=cursor, limit=limit)


@router.get(EVAL_RUNS_PATH + "/{run_id}", response_model=EvalRunOut)
async def get_eval_run_endpoint(
    kb_id: KbIdPath, run_id: RunIdPath, *, kb: ViewableDep, session: DbSessionDep
) -> EvalRunOut:
    return await eval_service.get_eval_run(session, uuid.UUID(kb.ref.resource_id), run_id)
