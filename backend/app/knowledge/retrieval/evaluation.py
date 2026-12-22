"""检索评测（docs/design/knowledge-v1.md 第 8.5 节）：Recall@5、MRR、vector_recall_at_5。

评测接口和换模型的校验（第 9 节）都用这里的 evaluate。
- 命中按段落的 content_sha 判定（按 sha 去重）：重建后段落 id 全变了，只要正文没变，用例照样有效；
- Recall@5：前 5 个段落里命中的期望段落数 / 期望段落数，再对用例求平均；
- MRR：第一个命中段落在前 10 名中的名次取倒数，没命中记 0；
- vector_recall_at_5：只看向量路自己的前 5 名，用来诊断模型本身的效果；
- 期望段落的 sha 在「在服务」的段落里一个都找不到的用例是失效用例，不参与计算，在报告里列出来；
  部分找不到时只按还在的那些算；
- 最多 4 条用例并发，每条用例用自己的会话（同一个 AsyncSession 不能并发用）；不按 token 预算截断；
- 计量用途一律 eval_run，带上库（knowledge-admin-v2.md 第 1.3 节）。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge.enums import DocumentStatus
from app.knowledge.retrieval.models import (
    RetrievalOutcome,
    RetrievalRequest,
    knowledge_attribution,
)
from app.knowledge.retrieval.service import RetrievalService
from app.knowledge.retrieval.trace import RetrievalTrace, vector_route
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.tables import DocumentTable, EvalCaseTable, KnowledgeBaseTable, ParagraphTable
from app.model_hub.domain import AttributionContext, UsagePurpose

__all__ = [
    "EVAL_CONCURRENCY",
    "CaseResult",
    "EvalCaseRecord",
    "EvalReport",
    "ParagraphBrief",
    "evaluate",
    "live_paragraph_briefs",
    "live_paragraph_shas",
    "load_eval_cases",
    "serving_paragraph_shas",
]

RECALL_DEPTH = 5
MRR_DEPTH = 10
EVAL_CONCURRENCY = 4
SCORE_DIGITS = 4
BRIEF_SNIPPET_CHARS = 240


@dataclass(frozen=True, slots=True)
class EvalCaseRecord:
    """expected_paragraph_shas 和 ids 一一对应，评测按它匹配。"""

    id: uuid.UUID
    question: str
    expected_paragraph_ids: tuple[uuid.UUID, ...]
    expected_paragraph_shas: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CaseResult:
    """一条用例的结果。first_hit_rank 是第一个命中段落在前 10 名里的名次，没命中为空。

    retrieved_paragraph_ids 是最终排序的前 10 个段落；errors 是这次检索里失败或降级的路。
    """

    case_id: uuid.UUID
    recall_at_5: float
    reciprocal_rank: float
    vector_recall_at_5: float
    first_hit_rank: int | None
    retrieved_paragraph_ids: tuple[uuid.UUID, ...]
    errors: tuple[str, ...] = ()

    def dump(self) -> dict[str, Any]:
        return {
            "case_id": str(self.case_id),
            "recall_at_5": round(self.recall_at_5, SCORE_DIGITS),
            "reciprocal_rank": round(self.reciprocal_rank, SCORE_DIGITS),
            "vector_recall_at_5": round(self.vector_recall_at_5, SCORE_DIGITS),
            "first_hit_rank": self.first_hit_rank,
            "retrieved_paragraph_ids": [str(pid) for pid in self.retrieved_paragraph_ids],
            "errors": list(self.errors),
        }


@dataclass(frozen=True, slots=True)
class EvalReport:
    """指标是 evaluated_count 条有效用例的平均值。

    evaluated_count 为 0 时指标都记 0，调用方应按「未评测」处理。
    """

    space_id: int
    case_count: int
    evaluated_count: int
    recall_at_5: float
    mrr: float
    vector_recall_at_5: float
    stale_case_ids: tuple[uuid.UUID, ...]
    per_case: tuple[CaseResult, ...]

    def dump(self) -> dict[str, Any]:
        return {
            "space_id": self.space_id,
            "case_count": self.case_count,
            "evaluated_count": self.evaluated_count,
            "recall_at_5": round(self.recall_at_5, SCORE_DIGITS),
            "mrr": round(self.mrr, SCORE_DIGITS),
            "vector_recall_at_5": round(self.vector_recall_at_5, SCORE_DIGITS),
            "stale_case_ids": [str(case_id) for case_id in self.stale_case_ids],
            "per_case": [case.dump() for case in self.per_case],
        }


def _eval_attribution() -> AttributionContext:
    return knowledge_attribution(None, purpose=UsagePurpose.EVAL_RUN)


def _for_eval(attribution: AttributionContext | None, kb_id: uuid.UUID) -> AttributionContext:
    """评测的检索记为 eval_run、带上库；调用方给的其余归属（提交人、驻留上限）原样保留。"""
    base = attribution if attribution is not None else _eval_attribution()
    return replace(base, kb_id=str(kb_id), purpose=UsagePurpose.EVAL_RUN)


@dataclass(frozen=True, slots=True)
class _Plan:
    kb_id: uuid.UUID
    space_id: int
    options: RetrievalOptions
    attribution: AttributionContext = field(default_factory=_eval_attribution)

    @property
    def override(self) -> Mapping[uuid.UUID, int]:
        return {self.kb_id: self.space_id}


@dataclass(frozen=True, slots=True)
class _Runnable:
    """一条能跑的用例，expected 是它还在服务的期望段落 sha（已去重，非空）。"""

    case: EvalCaseRecord
    expected: frozenset[str]


async def load_eval_cases(session: AsyncSession, kb_id: uuid.UUID) -> list[EvalCaseRecord]:
    """按创建顺序读出这个库的全部用例。"""
    case = EvalCaseTable
    stmt = (
        select(case.id, case.question, case.expected_paragraph_ids, case.expected_paragraph_shas)
        .where(case.kb_id == kb_id)
        .order_by(case.created_at, case.id)
    )
    result = await session.execute(stmt)
    return [
        EvalCaseRecord(
            id=row.id,
            question=row.question,
            expected_paragraph_ids=tuple(row.expected_paragraph_ids),
            expected_paragraph_shas=tuple(row.expected_paragraph_shas),
        )
        for row in result.all()
    ]


def _serving[*Ts](stmt: Select[*Ts], kb_id: uuid.UUID) -> Select[*Ts]:
    """在服务的段落：属于这个库、是文档的当前版本、文档不在删除中（停用的文档也算在服务）。"""
    paragraph, document = ParagraphTable, DocumentTable
    return stmt.join(document, document.id == paragraph.document_id).where(
        paragraph.kb_id == kb_id,
        paragraph.doc_version == document.active_version,
        document.status != DocumentStatus.DELETING.value,
    )


async def live_paragraph_shas(
    session: AsyncSession, kb_id: uuid.UUID, shas: Collection[str]
) -> frozenset[str]:
    """给定的 sha 里还能在这个库在服务的段落中找到的那些；走 (kb_id, content_sha) 索引。"""
    if not shas:
        return frozenset()
    stmt = _serving(
        select(ParagraphTable.content_sha).where(ParagraphTable.content_sha.in_(list(shas))),
        kb_id,
    ).distinct()
    result = await session.execute(stmt)
    return frozenset(result.scalars().all())


@dataclass(frozen=True, slots=True)
class ParagraphBrief:
    """期望段落的展示信息：这个 sha 对应的一个在服务段落，snippet 是正文开头。"""

    paragraph_id: uuid.UUID
    document_id: uuid.UUID
    document_name: str
    title_path: tuple[str, ...]
    snippet: str


async def live_paragraph_briefs(
    session: AsyncSession,
    kb_id: uuid.UUID,
    shas: Collection[str],
    prefer_ids: Collection[uuid.UUID] = (),
) -> dict[str, ParagraphBrief]:
    """给定 sha 里还在服务的那些，各取一个段落的展示信息；键就是 live_paragraph_shas 的结果。

    一个 sha 可能对应多个段落（正文相同）：优先用 prefer_ids 里的（用例存下的 id），其次按 id 取。
    重建后段落 id 变了、正文没变时，返回的是现在在服务的那个段落。
    """
    if not shas:
        return {}
    paragraph, document = ParagraphTable, DocumentTable
    order: list[Any] = [paragraph.content_sha]
    if prefer_ids:
        order.append(paragraph.id.in_(list(prefer_ids)).desc())
    stmt = _serving(
        select(
            paragraph.content_sha,
            paragraph.id,
            paragraph.document_id,
            document.name.label("document_name"),
            paragraph.title_path,
            func.left(paragraph.content, BRIEF_SNIPPET_CHARS).label("snippet"),
        )
        .select_from(paragraph)
        .where(paragraph.content_sha.in_(list(shas))),
        kb_id,
    ).order_by(*order, paragraph.id)
    rows = (await session.execute(stmt)).all()
    briefs: dict[str, ParagraphBrief] = {}
    for row in rows:  # 同一个 sha 取排序在前的那一个
        briefs.setdefault(
            row.content_sha,
            ParagraphBrief(
                paragraph_id=row.id,
                document_id=row.document_id,
                document_name=row.document_name,
                title_path=tuple(row.title_path or ()),
                snippet=row.snippet,
            ),
        )
    return briefs


async def serving_paragraph_shas(
    session: AsyncSession, kb_id: uuid.UUID, paragraph_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """建用例时用：给定段落里属于这个库且在服务的那些，返回段落 id 到 content_sha。"""
    if not paragraph_ids:
        return {}
    paragraph = ParagraphTable
    stmt = _serving(
        select(paragraph.id, paragraph.content_sha).where(paragraph.id.in_(list(paragraph_ids))),
        kb_id,
    )
    result = await session.execute(stmt)
    return {row.id: row.content_sha for row in result.all()}


async def _serving_space(session: AsyncSession, kb_id: uuid.UUID) -> int:
    stmt = select(KnowledgeBaseTable.space_id).where(KnowledgeBaseTable.id == kb_id)
    space_id = (await session.execute(stmt)).scalar_one_or_none()
    if space_id is None:
        raise ValueError(f"知识库不存在: {kb_id}")
    return int(space_id)


def _recall(ranked: Sequence[str], expected: frozenset[str]) -> float:
    """按 sha 去重：两个正文相同的段落同时排进前 5，只算命中一次。"""
    return len(expected.intersection(ranked)) / len(expected)


def _first_hit(ranked: Sequence[str], expected: frozenset[str]) -> int | None:
    return next((rank for rank, sha in enumerate(ranked, start=1) if sha in expected), None)


def _trace_errors(trace: RetrievalTrace) -> tuple[str, ...]:
    """失败或降级的路：一条用例的指标偏低时，先看是不是这次检索本身出了问题。"""
    errors = [f"{route.route}:{route.error}" for route in trace.routes if route.error]
    if trace.rerank is not None and trace.rerank.degraded:
        errors.append(f"rerank:{trace.rerank.degraded}:{trace.rerank.error}")
    if trace.rewrite is not None and trace.rewrite.degraded:
        errors.append(f"rewrite:{trace.rewrite.degraded}:{trace.rewrite.error}")
    return tuple(errors)


def _case_result(item: _Runnable, outcome: RetrievalOutcome, plan: _Plan) -> CaseResult:
    top = outcome.result.paragraphs[:MRR_DEPTH]
    ranked = tuple(paragraph.content_sha for paragraph in top)
    vector_top = outcome.route_paragraph_shas.get(vector_route(plan.space_id), ())[:RECALL_DEPTH]
    first = _first_hit(ranked, item.expected)
    return CaseResult(
        case_id=item.case.id,
        recall_at_5=_recall(ranked[:RECALL_DEPTH], item.expected),
        reciprocal_rank=1.0 / first if first is not None else 0.0,
        vector_recall_at_5=_recall(vector_top, item.expected),
        first_hit_rank=first,
        retrieved_paragraph_ids=tuple(paragraph.paragraph_id for paragraph in top),
        errors=_trace_errors(outcome.result.trace),
    )


async def _run_case(service: RetrievalService, plan: _Plan, item: _Runnable) -> CaseResult:
    request = RetrievalRequest(
        kb_ids=(plan.kb_id,),
        query=item.case.question,
        options=plan.options,
        attribution=plan.attribution,
    )
    outcome = await service.retrieve_detailed(
        request, space_override=plan.override, apply_budget=False
    )
    return _case_result(item, outcome, plan)


async def _run_isolated(
    service: RetrievalService, plan: _Plan, item: _Runnable, gate: asyncio.Semaphore
) -> CaseResult:
    async with gate, service.isolated() as scoped:
        return await _run_case(scoped, plan, item)


async def _run_cases(
    service: RetrievalService, plan: _Plan, items: Sequence[_Runnable]
) -> list[CaseResult]:
    """会话绑在单个连接上时没法另开会话，只能逐条跑。

    并发时任何一条失败就取消其余的，抛出第一条失败的原始异常（不包成 ExceptionGroup）。
    """
    if not service.can_isolate:
        return [await _run_case(service, plan, item) for item in items]
    gate = asyncio.Semaphore(EVAL_CONCURRENCY)
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(_run_isolated(service, plan, item, gate)) for item in items]
    except ExceptionGroup as failed:
        raise failed.exceptions[0] from failed
    return [task.result() for task in tasks]


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _runnable(cases: Sequence[EvalCaseRecord], live: frozenset[str]) -> list[_Runnable]:
    """每条用例只按还在服务的期望段落算；一个都不在的用例跳过。"""
    items = [_Runnable(case, live.intersection(case.expected_paragraph_shas)) for case in cases]
    return [item for item in items if item.expected]


async def evaluate(
    service: RetrievalService,
    *,
    kb_id: uuid.UUID,
    cases: Sequence[EvalCaseRecord],
    space_id: int | None = None,
    options: RetrievalOptions | None = None,
    attribution: AttributionContext | None = None,
) -> EvalReport:
    """space_id 为空时用知识库当前的服务空间。固定取前 10 名，覆盖 options 里的 top_n。

    attribution 为空时不带用户；评测作业、换模型校验传提交人。用途统一记为 eval_run。
    """
    session = service.session
    used_space = space_id if space_id is not None else await _serving_space(session, kb_id)
    wanted = {sha for case in cases for sha in case.expected_paragraph_shas}
    items = _runnable(cases, await live_paragraph_shas(session, kb_id, wanted))
    runnable_ids = {item.case.id for item in items}
    base = options if options is not None else RetrievalOptions.model_validate({})
    plan = _Plan(
        kb_id=kb_id,
        space_id=used_space,
        options=base.model_copy(update={"top_n": MRR_DEPTH}),
        attribution=_for_eval(attribution, kb_id),
    )
    results = await _run_cases(service, plan, items)
    return EvalReport(
        space_id=used_space,
        case_count=len(cases),
        evaluated_count=len(results),
        recall_at_5=_mean([result.recall_at_5 for result in results]),
        mrr=_mean([result.reciprocal_rank for result in results]),
        vector_recall_at_5=_mean([result.vector_recall_at_5 for result in results]),
        stale_case_ids=tuple(case.id for case in cases if case.id not in runnable_ids),
        per_case=tuple(results),
    )
