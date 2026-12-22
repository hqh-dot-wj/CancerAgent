"""知识库读数接口（knowledge-admin-v2.md 第 3.1、3.2 节）：本库花费、文档标签统计。

路径相对 /api/admin/v1/knowledge-bases，都要知识库的 view。本库花费按知识库守卫判权限，
不要求 model.read：模型中心的用量子门面本身不判权限。实现在 stats_service.py。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.iam.deps import DbSessionDep
from app.knowledge import stats_service
from app.knowledge.api.bases import ViewableKb
from app.knowledge.deps import ModelHubPortDep
from app.knowledge.schemas.documents_admin import TagCountOut
from app.knowledge.schemas.stats import KB_USAGE_DAYS_DEFAULT, KB_USAGE_DAYS_MAX, KbUsageOut

DOCUMENT_ID_MAX_LENGTH = 64

router = APIRouter()


@router.get("/{kb_id}/usage", response_model=KbUsageOut)
async def kb_usage_endpoint(
    kb_id: str,
    *,
    kb: ViewableKb,
    model_hub: ModelHubPortDep,
    days: Annotated[int, Query(ge=1, le=KB_USAGE_DAYS_MAX)] = KB_USAGE_DAYS_DEFAULT,
    document_id: Annotated[str | None, Query(max_length=DOCUMENT_ID_MAX_LENGTH)] = None,
) -> KbUsageOut:
    """最近 days 天本库（或其中一份文档）的模型调用合计，并按用途分组。"""
    return await stats_service.get_kb_usage(model_hub, kb, days=days, document_id=document_id)


@router.get("/{kb_id}/document-tags", response_model=list[TagCountOut])
async def document_tags_endpoint(
    kb_id: str, *, kb: ViewableKb, session: DbSessionDep
) -> list[TagCountOut]:
    """未删除文档的标签和文档数，按数量倒序，最多 TAG_COUNTS_MAX 个。"""
    return await stats_service.list_document_tags(session, kb)
