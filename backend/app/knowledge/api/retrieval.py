"""命中测试接口（K3，docs/design/knowledge-v1.md 第 11.4 节）。

路径相对 /api/admin/v1/knowledge-bases。命中测试会读出段落正文，要求 view：
只有 knowledge.manage_any 的人（能管不能看）做不了命中测试。命中测试是读操作，不记审计。
自选改写、重排模型要 edit（knowledge-admin-v2.md 第 0 节第 2 条）：只有 view 时 403，记一条拒绝；
自选的模型还要有「使用」（agent-v1.md 第 18.6 节），否则 403 PERMISSION_DENIED。
不自选时用库上配的模型，打开改写、库上又没配改写模型时不改写，执行详情里记 no_model。
守卫自己从 request.path_params 取 kb_id，路由函数仍声明这个路径参数，OpenAPI 才会列出它。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request

from app.core.audit import AuditSink
from app.iam.deps import AuditSinkDep, DbSessionDep, PrincipalDep, record_denial
from app.iam.permissions import ResourceType
from app.iam.principal import Principal
from app.iam.resource_deps import AuthorizedResource, require_resource
from app.knowledge.deps import KnowledgeSettingsDep, ModelHubPortDep
from app.knowledge.errors import hit_test_model_override_forbidden
from app.knowledge.model_access import OPTION_MODEL_FIELDS, ModelAccessDep
from app.knowledge.retrieval import RetrievalRequest, RetrievalService, knowledge_attribution
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.schemas.retrieval import CandidatePreviewOut, HitTestIn, HitTestOut
from app.model_hub.domain import UsagePurpose

router = APIRouter()

KB_ID_MAX_LENGTH = 64

view_guard = require_resource(ResourceType.KNOWLEDGE_BASE, "kb_id", "view")

ViewableDep = Annotated[AuthorizedResource, Depends(view_guard)]
KbIdPath = Annotated[str, Path(max_length=KB_ID_MAX_LENGTH)]


@dataclass(frozen=True, slots=True)
class _Caller:
    """命中测试的请求人：拒绝时记审计要用请求、审计接收器和登录人。"""

    request: Request
    audit: AuditSink
    principal: Principal


async def _caller(request: Request, audit: AuditSinkDep, principal: PrincipalDep) -> _Caller:
    return _Caller(request=request, audit=audit, principal=principal)


CallerDep = Annotated[_Caller, Depends(_caller)]


def _model_overrides(options: RetrievalOptions | None) -> list[str]:
    if options is None:
        return []
    return [name for name in OPTION_MODEL_FIELDS if getattr(options, name) is not None]


async def _check_model_overrides(
    caller: _Caller, kb: AuthorizedResource, options: RetrievalOptions | None
) -> None:
    """只有 view 的人只能用知识库设置里的模型；自选了就拒绝并记一条拒绝审计。"""
    fields = _model_overrides(options)
    if not fields or "edit" in kb.actions:
        return
    error = hit_test_model_override_forbidden()
    await record_denial(
        caller.request,
        caller.audit,
        caller.principal,
        error_code=error.code,
        summary={"fields": fields},
        resource_type=kb.ref.resource_type.value,
        resource_id=kb.ref.resource_id,
        resource_name=kb.ref.name,
    )
    raise error


@router.post("/{kb_id}/hit-test", response_model=HitTestOut)
async def hit_test_endpoint(
    kb_id: KbIdPath,
    data: HitTestIn,
    *,
    kb: ViewableDep,
    caller: CallerDep,
    session: DbSessionDep,
    model_hub: ModelHubPortDep,
    settings: KnowledgeSettingsDep,
    access: ModelAccessDep,
) -> HitTestOut:
    """返回带引用的段落和执行详情（各路名次与原始分、融合分、重排分、去向、耗时、预算）。"""
    await _check_model_overrides(caller, kb, data.options)
    await access.ensure_options_usable(data.options)
    target = uuid.UUID(kb.ref.resource_id)
    retrieval = RetrievalRequest(
        kb_ids=(target,),
        query=data.query,
        options=data.options,
        attribution=knowledge_attribution(
            caller.principal.user_id, kb_id=target, purpose=UsagePurpose.HIT_TEST
        ),
    )
    service = RetrievalService(session, model_hub, settings)
    outcome = await service.retrieve_detailed(retrieval)
    result, details = outcome.result, outcome.details
    previews = [
        CandidatePreviewOut.from_detail(details[item.chunk_id])
        for item in result.trace.candidates
        if item.chunk_id in details
    ]
    return HitTestOut.from_result(result, previews=previews, details=details)
