"""段落在线治理与反向关联问题索引 HTTP 接口（docs/design/knowledge-v2.md 第 2.2 节）。

路径相对 /api/admin/v1/knowledge-bases。读接口要 view，写接口要 edit。
生成问题自选的模型还要有「使用」（agent-v1.md 第 18.6 节），否则 403 PERMISSION_DENIED；
不自选时用库上配的改写模型，不查。
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter

from app.iam.deps import DbSessionDep
from app.knowledge import paragraph_questions, paragraphs_service
from app.knowledge.api.bases import EditableKb, ViewableKb
from app.knowledge.bases_service import KnowledgeContextDep
from app.knowledge.deps import ModelHubPortDep
from app.knowledge.model_access import ModelAccessDep
from app.knowledge.paragraph_chunks import ParagraphTarget
from app.knowledge.schemas.documents import ParagraphOut
from app.knowledge.schemas.paragraphs import (
    ParagraphCreateIn,
    ParagraphQuestionOut,
    ParagraphQuestionsAddIn,
    ParagraphQuestionsGeneratedOut,
    ParagraphQuestionsGenerateIn,
    ParagraphUpdateIn,
)

PARAGRAPHS_PATH = "/{kb_id}/documents/{document_id}/paragraphs"
PARAGRAPH_PATH = f"{PARAGRAPHS_PATH}/{{paragraph_id}}"
QUESTIONS_PATH = f"{PARAGRAPH_PATH}/questions"

router = APIRouter()


@router.post(PARAGRAPHS_PATH, response_model=ParagraphOut, status_code=HTTPStatus.CREATED)
async def create_paragraph_endpoint(
    kb_id: str,
    document_id: str,
    data: ParagraphCreateIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    model_hub: ModelHubPortDep,
) -> ParagraphOut:
    return await paragraphs_service.create_paragraph(
        ctx, kb, document_id, data, model_hub=model_hub
    )


@router.get(PARAGRAPH_PATH, response_model=ParagraphOut)
async def get_paragraph_endpoint(
    kb_id: str,
    document_id: str,
    paragraph_id: str,
    *,
    kb: ViewableKb,
    session: DbSessionDep,
) -> ParagraphOut:
    """当前在线版本的单个段落；不在当前版本时 404。"""
    return await paragraphs_service.get_paragraph(
        session, kb, ParagraphTarget(document_id, paragraph_id)
    )


@router.patch(PARAGRAPH_PATH, response_model=ParagraphOut)
async def update_paragraph_endpoint(
    kb_id: str,
    document_id: str,
    paragraph_id: str,
    data: ParagraphUpdateIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    model_hub: ModelHubPortDep,
) -> ParagraphOut:
    target = ParagraphTarget(document_id, paragraph_id)
    return await paragraphs_service.update_paragraph(ctx, kb, target, data, model_hub=model_hub)


@router.delete(PARAGRAPH_PATH, status_code=HTTPStatus.NO_CONTENT)
async def delete_paragraph_endpoint(
    kb_id: str,
    document_id: str,
    paragraph_id: str,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
) -> None:
    await paragraphs_service.delete_paragraph(ctx, kb, ParagraphTarget(document_id, paragraph_id))


@router.get(QUESTIONS_PATH, response_model=list[ParagraphQuestionOut])
async def list_paragraph_questions_endpoint(
    kb_id: str,
    document_id: str,
    paragraph_id: str,
    *,
    kb: ViewableKb,
    session: DbSessionDep,
) -> list[ParagraphQuestionOut]:
    return await paragraph_questions.list_paragraph_questions(
        session, kb, ParagraphTarget(document_id, paragraph_id)
    )


@router.post(
    QUESTIONS_PATH, response_model=list[ParagraphQuestionOut], status_code=HTTPStatus.CREATED
)
async def add_paragraph_questions_endpoint(
    kb_id: str,
    document_id: str,
    paragraph_id: str,
    data: ParagraphQuestionsAddIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    model_hub: ModelHubPortDep,
) -> list[ParagraphQuestionOut]:
    target = ParagraphTarget(document_id, paragraph_id)
    return await paragraph_questions.add_paragraph_questions(
        ctx, kb, target, data.questions, model_hub=model_hub
    )


@router.post(f"{QUESTIONS_PATH}/generate", response_model=ParagraphQuestionsGeneratedOut)
async def generate_paragraph_questions_endpoint(
    kb_id: str,
    document_id: str,
    paragraph_id: str,
    data: ParagraphQuestionsGenerateIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    model_hub: ModelHubPortDep,
    access: ModelAccessDep,
) -> ParagraphQuestionsGeneratedOut:
    await access.ensure_usable([data.model_or_route])
    target = ParagraphTarget(document_id, paragraph_id)
    return await paragraph_questions.generate_paragraph_questions(
        ctx, kb, target, data, model_hub=model_hub
    )


@router.delete(f"{QUESTIONS_PATH}/{{chunk_id}}", status_code=HTTPStatus.NO_CONTENT)
async def delete_paragraph_question_endpoint(
    kb_id: str,
    document_id: str,
    paragraph_id: str,
    chunk_id: str,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
) -> None:
    target = ParagraphTarget(document_id, paragraph_id)
    await paragraph_questions.delete_paragraph_question(ctx, kb, target, chunk_id)
