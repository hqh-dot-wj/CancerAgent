"""命中测试接口（K3，docs/design/knowledge-v1.md 第 11.4 节）。

路径相对 /api/admin/v1/knowledge-bases。命中测试会读出段落正文，要求 view：
只有 knowledge.manage_any 的人（能管不能看）做不了命中测试。命中测试是读操作，不记审计。
守卫自己从 request.path_params 取 kb_id，路由函数仍声明这个路径参数，OpenAPI 才会列出它。
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path

from app.iam.deps import DbSessionDep, PrincipalDep
from app.iam.permissions import ResourceType
from app.iam.resource_deps import AuthorizedResource, require_resource
from app.knowledge.deps import KnowledgeSettingsDep, ModelHubPortDep
from app.knowledge.retrieval import RetrievalRequest, RetrievalService, knowledge_attribution
from app.knowledge.retrieval.details import fetch_details
from app.knowledge.schemas.retrieval import (
    PREVIEW_SNIPPET_CHARS,
    CandidatePreviewOut,
    HitTestIn,
    HitTestOut,
)

router = APIRouter()

KB_ID_MAX_LENGTH = 64

view_guard = require_resource(ResourceType.KNOWLEDGE_BASE, "kb_id", "view")

ViewableDep = Annotated[AuthorizedResource, Depends(view_guard)]
KbIdPath = Annotated[str, Path(max_length=KB_ID_MAX_LENGTH)]


@router.post("/{kb_id}/hit-test", response_model=HitTestOut)
async def hit_test_endpoint(
    kb_id: KbIdPath,
    data: HitTestIn,
    *,
    kb: ViewableDep,
    principal: PrincipalDep,
    session: DbSessionDep,
    model_hub: ModelHubPortDep,
    settings: KnowledgeSettingsDep,
) -> HitTestOut:
    """返回带引用的段落和执行详情（各路名次、融合分、重排分、耗时）。"""
    request = RetrievalRequest(
        kb_ids=(uuid.UUID(kb.ref.resource_id),),
        query=data.query,
        options=data.options,
        attribution=knowledge_attribution(principal.user_id),
    )
    result = await RetrievalService(session, model_hub, settings).retrieve(request)
    candidate_ids = [item.chunk_id for item in result.trace.candidates]
    details = await fetch_details(session, candidate_ids)
    previews = [
        CandidatePreviewOut(
            chunk_id=str(cid),
            paragraph_id=str(details[cid].paragraph_id),
            document_id=str(details[cid].document_id),
            document_name=details[cid].document_name,
            title_path=list(details[cid].title_path),
            source_type=details[cid].source_type,
            snippet=details[cid].chunk_content[:PREVIEW_SNIPPET_CHARS],
            paragraph_content=details[cid].paragraph_content,
        )
        for cid in candidate_ids
        if cid in details
    ]
    return HitTestOut.from_result(result, previews=previews)
