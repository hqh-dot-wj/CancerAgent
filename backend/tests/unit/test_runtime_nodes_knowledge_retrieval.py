"""知识检索节点：请求、result、retrieval.done、没检索到和检索出错（agent-v1.md 第 3.2 节）。"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.agent.dsl import NodeType
from app.knowledge.errors import query_empty
from app.model_hub.domain import UsagePurpose
from app.runtime.engine.context import NodeOutcome
from app.runtime.engine.events import RetrievalDoneData, RunEventName
from app.runtime.enums import RunErrorCode
from app.runtime.nodes.knowledge_retrieval import KnowledgeRetrievalExecutor
from tests.helpers.runtime_fakes import TEST_PRINCIPAL, FakeNodeContext, run_meta
from tests.helpers.runtime_harness_fakes import KB_ID, OTHER_KB_ID, FakeRetrieval, node, paragraph

pytestmark = pytest.mark.unit

QUESTION = "年假几天"
BASE: dict[str, Any] = {
    "query": "{{#sys.query#}}",
    "kb_ids": [KB_ID, OTHER_KB_ID],
    "options": {"top_n": 4, "rerank": False},
}
LEAVE = paragraph("年假 5 天。", rerank_score=None, rrf_score=0.031, page_start=None)


def _ctx(retrieval: FakeRetrieval, **extra: Any) -> FakeNodeContext:
    return FakeNodeContext(retrieval=retrieval, **extra).set("sys", "query", QUESTION)


async def _run(ctx: FakeNodeContext, **config: Any) -> NodeOutcome:
    planned_node = node(NodeType.KNOWLEDGE_RETRIEVAL, {**BASE, **config}, node_id="kr")
    return await KnowledgeRetrievalExecutor().run(planned_node, ctx)


def _retrieval_done(ctx: FakeNodeContext) -> RetrievalDoneData:
    (event,) = ctx.emitted(RunEventName.RETRIEVAL_DONE)
    assert isinstance(event, RetrievalDoneData)
    return event


async def test_hits_become_the_result_and_the_event() -> None:
    retrieval = FakeRetrieval(paragraphs=(LEAVE,))
    ctx = _ctx(retrieval)
    outcome = await _run(ctx)
    assert outcome.status == "succeeded"
    assert outcome.outputs == {
        "result": [
            {
                "paragraph_id": str(LEAVE.paragraph_id),
                "kb_id": KB_ID,
                "document_id": str(LEAVE.document_id),
                "document_name": "员工手册",
                "title_path": ["第三章", "请假"],
                "page_start": None,
                "page_end": None,
                "score": 0.031,
                "content": "年假 5 天。",
            }
        ]
    }
    event = _retrieval_done(ctx)
    assert event.node_id == "kr"
    assert [item.paragraph_id for item in event.citations] == [str(LEAVE.paragraph_id)]
    assert ctx.missed == []
    assert outcome.usage is None
    assert outcome.detail is not None
    detail = outcome.detail["retrieval"]
    assert (detail["query"], detail["hits"]) == (QUESTION, 1)
    assert detail["trace"]["rewritten_queries"] == ["改写后的问题"]
    assert "candidates" not in detail["trace"]


async def test_outputs_match_the_declared_outputs() -> None:
    planned_node = node(NodeType.KNOWLEDGE_RETRIEVAL, BASE)
    outcome = await KnowledgeRetrievalExecutor().run(planned_node, _ctx(FakeRetrieval()))
    assert set(outcome.outputs) == {output.name for output in planned_node.outputs}


async def test_request_carries_principal_and_retrieval_attribution() -> None:
    retrieval = FakeRetrieval(paragraphs=(LEAVE,))
    meta = run_meta(purpose=UsagePurpose.AGENT_TASK, conversation_id=None)
    await _run(_ctx(retrieval, meta=meta))
    (request,) = retrieval.requests
    assert request.kb_ids == (uuid.UUID(KB_ID), uuid.UUID(OTHER_KB_ID))
    assert request.query == QUESTION
    assert request.options is not None
    assert (request.options.top_n, request.options.rerank) == (4, False)
    assert request.principal == TEST_PRINCIPAL
    assert request.history == ()
    attribution = request.attribution
    assert attribution.purpose is UsagePurpose.RETRIEVAL
    assert attribution.run_id == "run_test"
    assert attribution.agent_id == "agent_test"
    assert attribution.agent_version_id == "version_test"
    assert attribution.user_id == "usr_tester"
    assert attribution.department_id == "grp_dev"
    assert attribution.conversation_id is None


async def test_no_hit_succeeds_with_an_empty_result_and_reports_the_query() -> None:
    ctx = _ctx(FakeRetrieval(), meta=run_meta(debug=True))
    outcome = await _run(ctx)
    assert outcome.status == "succeeded"
    assert outcome.outputs == {"result": []}
    assert _retrieval_done(ctx).citations == []
    assert ctx.missed == [((KB_ID, OTHER_KB_ID), QUESTION)]


async def test_blank_query_skips_retrieval() -> None:
    retrieval = FakeRetrieval(paragraphs=(LEAVE,))
    ctx = _ctx(retrieval).set("sys", "query", "")
    outcome = await _run(ctx)
    assert outcome.outputs == {"result": []}
    assert retrieval.requests == []
    assert ctx.missed == []
    assert outcome.detail is not None
    assert outcome.detail["retrieval"]["skipped"] is True


@pytest.mark.parametrize("error", [query_empty(), TimeoutError("pg 10.1.2.3 timed out")])
async def test_retrieval_error_fails_without_an_event(error: Exception) -> None:
    ctx = _ctx(FakeRetrieval(error=error))
    outcome = await _run(ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.RETRIEVAL_FAILED
    assert "10.1.2.3" not in outcome.error.message
    assert ctx.emitted(RunEventName.RETRIEVAL_DONE) == []
    assert ctx.missed == []
