"""段落在线治理与反向关联问题索引集成测试（真实 PostgreSQL + 混合检索验证）。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.knowledge.ingest.chunk_stage import (
    ParagraphCarryOver,
    VersionTarget,
    build_version_rows,
)
from app.knowledge.ingest.parsing import Block, BlockKind
from app.knowledge.router import router as knowledge_router
from app.knowledge.schemas.common import ChunkPolicy
from app.knowledge.tables import DocumentTable, KnowledgeBaseTable
from app.knowledge.text import EMPTY_TRIE, paragraph_sha
from app.knowledge.vectors import SpaceLayout
from app.model_hub.domain import UsagePurpose
from tests.helpers.knowledge_app import KnowledgeTestApp, build_knowledge_app, create_user
from tests.helpers.knowledge_bases_support import kb_url
from tests.helpers.knowledge_fakes import FakeModelHub, chat_response
from tests.helpers.knowledge_seed import seed_chunks, seed_document, seed_kb, seed_vectors

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

SPACE_PRIMARY = 1
SPACE_PENDING = 2
DIMS = 32


@pytest.fixture
async def kapp(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[KnowledgeTestApp]:
    hub = FakeModelHub()
    hub.add_space(SPACE_PRIMARY, dims=DIMS)
    hub.add_space(SPACE_PENDING, dims=DIMS)
    harness = build_knowledge_app(
        knowledge_router, pg_session_factory, settings=test_settings, prefix="", model_hub=hub
    )
    try:
        yield harness
    finally:
        await harness.aclose()


async def _seed_two_space_doc(
    kapp: KnowledgeTestApp, owner_id: str
) -> tuple[uuid.UUID, uuid.UUID, list[uuid.UUID]]:
    """构造带迁移目标空间（写集合含两个空间）的知识库与一篇两段落就绪文档。"""
    async with kapp.factory() as session:
        kb = await seed_kb(
            session, owner_id=owner_id, space_id=SPACE_PRIMARY, pending_space_id=SPACE_PENDING
        )
        doc = await seed_document(session, kb, name="报销制度.md")
        chunks = await seed_chunks(
            session,
            doc,
            ["差旅住宿标准为一线城市每晚五百元。", "财务冲销需提交纸质审批单并由部门主管签字。"],
            title_path=("财务制度",),
        )
        for sid in (SPACE_PRIMARY, SPACE_PENDING):
            layout = SpaceLayout.from_space(kapp.model_hub.spaces[sid])
            await seed_vectors(session, kb_id=kb.id, layout=layout, hub=kapp.model_hub)
        await session.commit()
        return kb.id, doc.id, [c.paragraph_id for c in chunks]


async def test_online_edit_toggle_create_delete_and_hit_test(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "para_owner")
    client = await kapp.login(owner)
    kb_id, doc_id, [p1, p2] = await _seed_two_space_doc(kapp, owner.id)
    paras_url = kb_url(kb_id, "documents", doc_id, "paragraphs")

    # 1. 在线改正文后立即能按新关键词检索到
    patched = await client.patch(
        f"{paras_url}/{p1}",
        json={
            "title_path": ["财务制度", "住宿标准"],
            "content": "特大城市差旅住宿上限调整为八百八十元。",
        },
    )
    assert patched.status_code == HTTPStatus.OK, patched.text
    assert patched.json()["title_path"] == ["财务制度", "住宿标准"]

    hit = await client.post(kb_url(kb_id, "hit-test"), json={"query": "八百八十元"})
    assert hit.status_code == HTTPStatus.OK
    assert hit.json()["results"][0]["paragraph_id"] == str(p1)

    # 2. 停用段落 p1 后不再被命中；整篇文档先停用再启用后，p1 依然保持停用！
    disabled = await client.patch(f"{paras_url}/{p1}", json={"enabled": False})
    assert disabled.status_code == HTTPStatus.OK
    assert disabled.json()["enabled"] is False
    miss = await client.post(kb_url(kb_id, "hit-test"), json={"query": "八百八十元"})
    assert all(r["paragraph_id"] != str(p1) for r in miss.json()["results"])

    await client.post(kb_url(kb_id, "documents", doc_id, "disable"))
    await client.post(kb_url(kb_id, "documents", doc_id, "enable"))
    still_miss = await client.post(kb_url(kb_id, "hit-test"), json={"query": "八百八十元"})
    assert all(r["paragraph_id"] != str(p1) for r in still_miss.json()["results"])

    # 3. 手工追加一段，然后删除两段，验证剩最后一段时拒绝删除
    created = await client.post(
        paras_url,
        json={"title_path": ["补充说明"], "content": "遗失增值税专用发票需提供开票方盖章证明。"},
    )
    assert created.status_code == HTTPStatus.CREATED
    p3 = created.json()["id"]

    assert (await client.delete(f"{paras_url}/{p1}")).status_code == HTTPStatus.NO_CONTENT
    assert (await client.delete(f"{paras_url}/{p2}")).status_code == HTTPStatus.NO_CONTENT
    protected = await client.delete(f"{paras_url}/{p3}")
    assert protected.status_code == HTTPStatus.CONFLICT
    assert protected.json()["code"] == "LAST_PARAGRAPH_PROTECTED"

    # 在线改段、补段的向量化记在操作人名下（ingest_embed，带库和文档）；命中测试的查询向量另记
    used = {
        (item.purpose, item.kb_id, item.document_id, item.user_id)
        for item in kapp.model_hub.attributed("embed")
    }
    assert used == {
        (UsagePurpose.INGEST_EMBED, str(kb_id), str(doc_id), owner.id),
        (UsagePurpose.HIT_TEST, str(kb_id), None, owner.id),
    }


async def test_reverse_questions_bind_generate_and_carry_over(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "q_owner")
    client = await kapp.login(owner)
    kb_id, doc_id, [_, p2] = await _seed_two_space_doc(kapp, owner.id)
    q_url = kb_url(kb_id, "documents", doc_id, "paragraphs", p2, "questions")

    # 1. 手工反向绑定一条与原文措辞完全不同的口语问题，检索该口语问题能精准命中原段落并归并正文
    bound = await client.post(q_url, json={"questions": ["报销发票填错了怎么退回重开"]})
    assert bound.status_code == HTTPStatus.CREATED, bound.text
    [saved_q] = bound.json()
    assert saved_q["question"] == "报销发票填错了怎么退回重开"

    hit = await client.post(kb_url(kb_id, "hit-test"), json={"query": "报销发票填错了怎么退回重开"})
    assert hit.status_code == HTTPStatus.OK
    top = hit.json()["results"][0]
    assert top["paragraph_id"] == str(p2)
    assert "财务冲销需提交纸质审批单" in top["content"]

    # 2. 调 AI 反向生成关联问题并自动保存：不指定模型时用库上的查询改写模型，都没有时 400
    kapp.model_hub.chat_handler = lambda req: chat_response(
        '{"questions": ["红字冲账找谁签字", "费用冲销单怎么办理"]}', model=req.model_or_route
    )
    no_model = await client.post(f"{q_url}/generate", json={"count": 2, "save": True})
    assert no_model.status_code == HTTPStatus.BAD_REQUEST
    assert no_model.json()["code"] == "MODEL_TARGET_REQUIRED"
    async with kapp.factory() as session:
        await session.execute(
            update(KnowledgeBaseTable)
            .where(KnowledgeBaseTable.id == kb_id)
            .values(query_model_or_route="kb-chat")
        )
        await session.commit()
    gen = await client.post(f"{q_url}/generate", json={"count": 2, "save": True})
    assert gen.status_code == HTTPStatus.OK, gen.text
    assert len(gen.json()["saved"]) == 2
    [chat] = kapp.model_hub.chat_calls
    assert chat.model_or_route == "kb-chat"
    assert (chat.attribution.purpose, chat.attribution.kb_id, chat.attribution.document_id) == (
        UsagePurpose.QUESTION_GENERATE,
        str(kb_id),
        str(doc_id),
    )
    bound_embeds = [
        item
        for item in kapp.model_hub.attributed("embed")
        if item.purpose is UsagePurpose.INGEST_EMBED
    ]
    assert bound_embeds
    assert {(item.kb_id, item.document_id) for item in bound_embeds} == {(str(kb_id), str(doc_id))}

    listed = await client.get(q_url)
    assert len(listed.json()) == 3
    paras = (await client.get(kb_url(kb_id, "documents", doc_id, "paragraphs"))).json()["items"]
    p2_item = next(item for item in paras if item["id"] == str(p2))
    assert p2_item["question_count"] == 3

    # 3. 删除一条关联问题
    removed = await client.delete(f"{q_url}/{saved_q['id']}")
    assert removed.status_code == HTTPStatus.NO_CONTENT
    assert len((await client.get(q_url)).json()) == 2

    # 4. 文档重新分块时按段落 content_sha 自动继承关联问题与停用状态
    body = "财务冲销需提交纸质审批单并由部门主管签字。"
    sha = paragraph_sha(body)
    rows = build_version_rows(
        VersionTarget(doc_id, kb_id, 2, 0),
        (Block(BlockKind.PARAGRAPH, body),),
        ChunkPolicy.model_validate({}),
        EMPTY_TRIE,
        carry_over={sha: ParagraphCarryOver(enabled=False, questions=("红字冲账找谁签字",))},
    )
    assert rows.paragraphs[0]["enabled"] is False
    assert [c["source_type"] for c in rows.chunks] == [0, 1]
    assert rows.chunks[1]["content"] == "红字冲账找谁签字"


async def test_get_paragraph_reads_only_the_serving_version(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "get_para_owner")
    client = await kapp.login(owner)
    kb_id, doc_id, [p1, _] = await _seed_two_space_doc(kapp, owner.id)
    para_url = kb_url(kb_id, "documents", doc_id, "paragraphs", p1)

    got = await client.get(para_url)
    assert got.status_code == HTTPStatus.OK, got.text
    body = got.json()
    assert body["id"] == str(p1)
    assert "五百元" in body["content"]
    assert body["title_path"] == ["财务制度"]
    assert body["question_count"] == 0

    bound = await client.post(f"{para_url}/questions", json={"questions": ["出差住酒店能报多少"]})
    assert bound.status_code == HTTPStatus.CREATED, bound.text
    assert (await client.get(para_url)).json()["question_count"] == 1

    missing = await client.get(kb_url(kb_id, "documents", doc_id, "paragraphs", uuid.uuid4()))
    assert missing.status_code == HTTPStatus.NOT_FOUND
    assert missing.json()["code"] == "PARAGRAPH_NOT_FOUND"
    no_doc = await client.get(kb_url(kb_id, "documents", uuid.uuid4(), "paragraphs", p1))
    assert no_doc.status_code == HTTPStatus.NOT_FOUND
    assert no_doc.json()["code"] == "DOCUMENT_NOT_FOUND"

    # 文档重建出新版本后，旧版本的段落不再可读
    async with kapp.factory() as session:
        await session.execute(
            update(DocumentTable)
            .where(DocumentTable.id == doc_id)
            .values(active_version=DocumentTable.active_version + 1)
        )
        await session.commit()
    stale = await client.get(para_url)
    assert stale.status_code == HTTPStatus.NOT_FOUND
    assert stale.json()["code"] == "PARAGRAPH_NOT_FOUND"
