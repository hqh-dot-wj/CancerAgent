"""知识库各调用点的计量归属（knowledge-admin-v2.md 第 1.3 节）。

直接调各入口，断言 FakeModelHub 记下的用途、库、文档、用户；入库、OCR、图片、在线改段、评测、
回填在各自的集成测试里另有断言。另测查询改写的单独超时、写集合在补算后又变时的 409。
"""

from __future__ import annotations

import asyncio
import uuid
from http import HTTPStatus
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.knowledge.eval_synthesize import _generate_one, _SampledParagraph
from app.knowledge.paragraph_chunks import PreparedChunk, store_chunks_and_vectors
from app.knowledge.retrieval import query_rewrite
from app.knowledge.retrieval.evaluation import _for_eval
from app.knowledge.retrieval.models import knowledge_attribution, retrieval_attribution
from app.knowledge.retrieval.query_rewrite import resolve_search_queries
from app.knowledge.retrieval.rerank import call_rerank
from app.knowledge.spaces.backfill import Lease
from app.knowledge.spaces.backfill import _attribution as backfill_attribution
from app.knowledge.vectors import ChunkToEmbed
from app.model_hub.domain import ChatRequest, ChatResponse, DataResidency, UsagePurpose
from tests.helpers.knowledge_fakes import FakeModelHub, chat_response

pytestmark = pytest.mark.unit

KB_ID = uuid.uuid4()
DOC_ID = uuid.uuid4()
USER = "usr_tester"


def test_knowledge_attribution_carries_scope_and_residency() -> None:
    item = knowledge_attribution(
        USER, kb_id=KB_ID, document_id=DOC_ID, purpose=UsagePurpose.INGEST_EMBED
    )
    assert (item.user_id, item.kb_id, item.document_id) == (USER, str(KB_ID), str(DOC_ID))
    assert item.purpose is UsagePurpose.INGEST_EMBED
    assert item.max_data_residency is DataResidency.OVERSEAS  # 默认不收紧（第 0 节）
    ocr = knowledge_attribution(USER, purpose=UsagePurpose.OCR, residency=DataResidency.INTERNAL)
    assert (ocr.kb_id, ocr.document_id, ocr.max_data_residency) == (
        None,
        None,
        DataResidency.INTERNAL,
    )


def test_retrieval_defaults_to_hit_test_and_fills_single_kb() -> None:
    bare = knowledge_attribution(USER, purpose=None)
    single = retrieval_attribution(bare, (KB_ID,))
    assert (single.purpose, single.kb_id, single.user_id) == (
        UsagePurpose.HIT_TEST,
        str(KB_ID),
        USER,
    )
    many = retrieval_attribution(bare, (KB_ID, uuid.uuid4()))
    assert (many.purpose, many.kb_id) == (UsagePurpose.HIT_TEST, None)  # 多库不填库


def test_retrieval_keeps_caller_purpose_and_kb() -> None:
    other = uuid.uuid4()
    evaluating = knowledge_attribution(USER, kb_id=other, purpose=UsagePurpose.EVAL_RUN)
    kept = retrieval_attribution(evaluating, (KB_ID,))
    assert kept is evaluating


def test_eval_forces_eval_run_and_keeps_the_rest() -> None:
    assert _for_eval(None, KB_ID).purpose is UsagePurpose.EVAL_RUN
    assert _for_eval(None, KB_ID).kb_id == str(KB_ID)
    given = knowledge_attribution(USER, purpose=None, residency=DataResidency.DOMESTIC)
    forced = _for_eval(given, KB_ID)
    assert (forced.purpose, forced.kb_id, forced.user_id, forced.max_data_residency) == (
        UsagePurpose.EVAL_RUN,
        str(KB_ID),
        USER,
        DataResidency.DOMESTIC,
    )


def _chunk(document_id: uuid.UUID) -> ChunkToEmbed:
    return ChunkToEmbed(chunk_id=uuid.uuid4(), document_id=document_id, content_sha="x", text="t")


def test_backfill_names_the_document_only_for_single_document_batches() -> None:
    lease = Lease(
        migration_id=uuid.uuid4(),
        token=uuid.uuid4(),
        kb_id=KB_ID,
        from_space_id=1,
        to_space_id=2,
        cursor=None,
        created_by=USER,
    )
    single = backfill_attribution(lease, [_chunk(DOC_ID), _chunk(DOC_ID)])
    assert (single.purpose, single.kb_id, single.document_id, single.user_id) == (
        UsagePurpose.SPACE_BACKFILL,
        str(KB_ID),
        str(DOC_ID),
        USER,
    )
    mixed = backfill_attribution(lease, [_chunk(DOC_ID), _chunk(uuid.uuid4())])
    assert mixed.document_id is None


async def test_rewrite_and_rerank_use_the_given_attribution() -> None:
    hub = FakeModelHub()
    hub.chat_handler = lambda req: chat_response('{"queries": ["改写后"]}', model="m")
    attribution = retrieval_attribution(knowledge_attribution(USER, purpose=None), (KB_ID,))
    rewrite = await resolve_search_queries(
        hub, query="原问题", history=(), enabled=True, target="@rewrite", attribution=attribution
    )
    assert (rewrite.queries, rewrite.rewritten) == (("改写后",), ("改写后",))
    outcome = await call_rerank(
        hub, target="@rerank", query="原问题", documents=["甲", "乙"], attribution=attribution
    )
    assert outcome.scores is not None
    assert [kind for kind, _ in hub.attributions] == ["chat", "rerank"]
    assert {item for _, item in hub.attributions} == {attribution}
    assert attribution.purpose is UsagePurpose.HIT_TEST


class _SlowHub(FakeModelHub):
    async def chat(self, request: ChatRequest) -> ChatResponse:
        await asyncio.sleep(1)
        return await super().chat(request)


async def test_rewrite_has_its_own_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(query_rewrite, "REWRITE_TIMEOUT_SECONDS", 0.01)
    result = await resolve_search_queries(
        _SlowHub(),
        query="原问题",
        history=(),
        enabled=True,
        target="@rewrite",
        attribution=knowledge_attribution(USER, purpose=UsagePurpose.HIT_TEST),
    )
    # 超时降级：用原问题检索，执行详情记 timeout
    assert (result.queries, result.rewritten) == (("原问题",), ())
    assert result.trace is not None and result.trace.degraded == query_rewrite.DEGRADED_TIMEOUT


async def test_synthesize_passes_eval_synthesize_attribution() -> None:
    hub = FakeModelHub()
    hub.chat_handler = lambda req: chat_response('{"question": "差旅怎么报销"}', model="m")
    attribution = knowledge_attribution(USER, kb_id=KB_ID, purpose=UsagePurpose.EVAL_SYNTHESIZE)
    sample = _SampledParagraph(uuid.uuid4(), DOC_ID, "制度.md", ("差旅",), "差旅报销流程……")
    out = await _generate_one(hub, "@chat", attribution, sample)
    assert out is not None and out.question == "差旅怎么报销"
    assert hub.attributed("chat") == [attribution]


async def test_write_set_change_after_backfill_is_a_clear_conflict() -> None:
    """补算过一次后写集合又多了空间：不抛 KeyError，报 409 WRITE_SET_CHANGED。"""
    prepared = [PreparedChunk(row={"id": uuid.uuid4()}, embed_input="t")]
    with pytest.raises(AppError) as caught:
        await store_chunks_and_vectors(
            cast(AsyncSession, object()),  # 校验在碰会话之前
            kb_id=KB_ID,
            prepared=prepared,
            embeddings={},
            write_set=(1, 2),
        )
    assert (caught.value.status_code, caught.value.code) == (
        HTTPStatus.CONFLICT,
        "WRITE_SET_CHANGED",
    )
