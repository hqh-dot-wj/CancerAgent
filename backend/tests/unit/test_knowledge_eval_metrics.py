"""评测指标的计算：按 content_sha 判定命中并去重，部分失效只按还在的算，全部失效的跳过。"""

from __future__ import annotations

import uuid

import pytest

from app.knowledge.retrieval import (
    EvalCaseRecord,
    RetrievalOutcome,
    RetrievalResult,
    RetrievalTrace,
    RetrievedParagraph,
    RouteTrace,
)
from app.knowledge.retrieval.evaluation import (
    MRR_DEPTH,
    RECALL_DEPTH,
    _case_result,
    _Plan,
    _runnable,
)
from app.knowledge.retrieval.trace import RerankTrace, vector_route
from app.knowledge.schemas.common import RetrievalOptions

pytestmark = pytest.mark.unit

SPACE = 1


def paragraph(sha: str) -> RetrievedParagraph:
    return RetrievedParagraph(
        paragraph_id=uuid.uuid4(),
        kb_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        document_name="手册.txt",
        title_path=(),
        content="正文",
        page_start=None,
        page_end=None,
        chunk_ids=(uuid.uuid4(),),
        rrf_score=0.01,
        rerank_score=None,
        vector_distance=None,
        token_count=2,
        content_sha=sha,
    )


def case(*shas: str) -> EvalCaseRecord:
    return EvalCaseRecord(
        id=uuid.uuid4(),
        question="怎么安装",
        expected_paragraph_ids=tuple(uuid.uuid4() for _ in shas),
        expected_paragraph_shas=shas,
    )


def outcome(
    ranked: list[str], vector: tuple[str, ...] = (), trace: RetrievalTrace | None = None
) -> RetrievalOutcome:
    return RetrievalOutcome(
        result=RetrievalResult(
            paragraphs=tuple(paragraph(sha) for sha in ranked),
            trace=trace or RetrievalTrace(),
        ),
        route_paragraph_shas={vector_route(SPACE): vector},
    )


PLAN = _Plan(kb_id=uuid.uuid4(), space_id=SPACE, options=RetrievalOptions.model_validate({}))


def test_runnable_keeps_only_live_expected_and_skips_fully_stale() -> None:
    partial, stale, alive = case("a", "gone"), case("gone", "lost"), case("b", "b")
    items = _runnable([partial, stale, alive], frozenset({"a", "b"}))
    assert [(item.case.id, item.expected) for item in items] == [
        (partial.id, frozenset({"a"})),
        (alive.id, frozenset({"b"})),
    ]


def test_case_result_matches_by_sha_and_counts_duplicates_once() -> None:
    [item] = _runnable([case("a", "b")], frozenset({"a", "b"}))
    # 两个正文相同的段落（同一个 sha）都排进前 5，只算命中一次
    result = _case_result(item, outcome(["x", "a", "a", "y", "z", "b"], vector=("b",)), PLAN)
    assert result.recall_at_5 == pytest.approx(0.5)
    assert result.first_hit_rank == len(["x", "a"])
    assert result.reciprocal_rank == pytest.approx(1 / len(["x", "a"]))
    assert result.vector_recall_at_5 == pytest.approx(0.5)
    assert len(result.retrieved_paragraph_ids) == len(["x", "a", "a", "y", "z", "b"])


def test_case_result_depths() -> None:
    [item] = _runnable([case("hit")], frozenset({"hit"}))
    misses = [f"m{i}" for i in range(MRR_DEPTH)]
    beyond_recall = misses[:RECALL_DEPTH] + ["hit"]
    result = _case_result(
        item, outcome(beyond_recall, vector=(*misses[:RECALL_DEPTH], "hit")), PLAN
    )
    assert result.recall_at_5 == 0.0
    assert result.vector_recall_at_5 == 0.0
    assert result.first_hit_rank == RECALL_DEPTH + 1
    beyond_mrr = _case_result(item, outcome([*misses, "hit"]), PLAN)
    assert beyond_mrr.first_hit_rank is None
    assert beyond_mrr.reciprocal_rank == 0.0
    assert len(beyond_mrr.retrieved_paragraph_ids) == MRR_DEPTH


def test_case_result_lists_failed_and_degraded_routes() -> None:
    [item] = _runnable([case("a")], frozenset({"a"}))
    trace = RetrievalTrace(
        routes=(
            RouteTrace(route=vector_route(SPACE), error="EMBED_FAILED:FAKE"),
            RouteTrace(route="kw"),
        ),
        rerank=RerankTrace(model_or_route="@rerank", degraded="error", error="UPSTREAM_DOWN"),
    )
    result = _case_result(item, outcome(["a"], trace=trace), PLAN)
    assert result.errors == ("v:1:EMBED_FAILED:FAKE", "rerank:error:UPSTREAM_DOWN")
    assert result.dump()["errors"] == list(result.errors)
