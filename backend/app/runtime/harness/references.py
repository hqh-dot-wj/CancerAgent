"""检索与资料：调检索服务，把结果转成引用和资料区的条目（docs/design/agent-v1.md 第 3.2、15.1 节）。

智能体节点的自带检索和知识检索节点共用。检索带上发起人的 Principal（开了 access_controlled 的库
按他的授权过滤）和同一套计量归属（purpose 为 retrieval）。没检索到时记下查询，由引擎在运行结束后
上报待优化问题池，调试运行由引擎忽略。检索出错（不是没检索到）时节点失败：RETRIEVAL_FAILED。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import chain
from typing import Any

from pydantic import ValidationError

from app.core.errors import AppError
from app.core.utils.json_util import dumps_str
from app.knowledge.retrieval import RetrievalRequest, RetrievalResult, RetrievedParagraph
from app.knowledge.schemas.common import RetrievalOptions
from app.model_hub.domain import UsagePurpose
from app.runtime.engine.context import (
    HistoryTurn,
    NodeContext,
    NodeExecutionError,
    RunCancelledError,
)
from app.runtime.engine.events import Citation, RetrievedItem
from app.runtime.enums import RunErrorCode
from app.runtime.harness.calls import run_attribution
from app.runtime.harness.prompting import Reference

__all__ = [
    "Material",
    "Retrieved",
    "citation_of",
    "context_materials",
    "item_of",
    "material_of",
    "merge_materials",
    "paragraph_material",
    "retrieve",
]

logger = logging.getLogger(__name__)

TITLE_SEPARATOR = " > "
# 执行详情里的候选列表最多上百条，步骤里只留各路、重排、改写和耗时
_TRACE_DROPPED = frozenset({"candidates"})


@dataclass(frozen=True, slots=True)
class Material:
    """资料区里的一段。检索结果带 citation，按 paragraph_id 去重；别的上游对象没有引用。"""

    reference: Reference
    citation: Citation | None = None


@dataclass(frozen=True, slots=True)
class Retrieved:
    """一次检索的结果。searched 为假表示没真的去检索：没选知识库，或查询是空的。"""

    paragraphs: tuple[RetrievedParagraph, ...] = ()
    searched: bool = False
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def items(self) -> tuple[RetrievedItem, ...]:
        return tuple(item_of(paragraph) for paragraph in self.paragraphs)


def item_of(paragraph: RetrievedParagraph) -> RetrievedItem:
    """有重排分时用重排分，没有就用 RRF 分：和检索服务里段落排序用的分数一致。"""
    score = paragraph.rerank_score if paragraph.rerank_score is not None else paragraph.rrf_score
    return RetrievedItem(
        paragraph_id=str(paragraph.paragraph_id),
        kb_id=str(paragraph.kb_id),
        document_id=str(paragraph.document_id),
        document_name=paragraph.document_name,
        title_path=list(paragraph.title_path),
        content=paragraph.content,
        page_start=paragraph.page_start,
        page_end=paragraph.page_end,
        score=score,
    )


def citation_of(item: RetrievedItem) -> Citation:
    return Citation.model_validate(item.model_dump(exclude={"content"}))


def _title(item: RetrievedItem) -> str:
    return f"《{item.document_name}》 {TITLE_SEPARATOR.join(item.title_path)}".rstrip()


def material_of(item: RetrievedItem) -> Material:
    return Material(Reference(title=_title(item), content=item.content), citation_of(item))


def paragraph_material(paragraph: RetrievedParagraph) -> Material:
    """自带检索的一段。开了邻段补全时，前后的邻段按原文顺序拼进资料（knowledge-v2.md 2.4 节）。"""
    item = item_of(paragraph)
    content = "\n\n".join((*paragraph.context_before, paragraph.content, *paragraph.context_after))
    return Material(Reference(title=_title(item), content=content), citation_of(item))


def _context_material(item: dict[str, Any]) -> Material:
    try:
        return material_of(RetrievedItem.model_validate(item))
    except ValidationError:
        return Material(Reference(title="", content=dumps_str(item)))


def context_materials(value: Any) -> tuple[Material, ...]:
    """context 引用的上游结果。被跳过的节点是 None；不是对象的项忽略。"""
    if not isinstance(value, list):
        return ()
    return tuple(_context_material(item) for item in value if isinstance(item, dict))


def merge_materials(*groups: Sequence[Material]) -> tuple[Material, ...]:
    """按给出的顺序合并，同一段落只留第一次出现的。"""
    seen: set[str] = set()
    merged: list[Material] = []
    for material in chain.from_iterable(groups):
        key = material.citation.paragraph_id if material.citation is not None else None
        if key is not None and key in seen:
            continue
        if key is not None:
            seen.add(key)
        merged.append(material)
    return tuple(merged)


def _kb_uuids(kb_ids: Sequence[str]) -> tuple[uuid.UUID, ...]:
    try:
        return tuple(uuid.UUID(kb_id) for kb_id in kb_ids)
    except ValueError as exc:
        raise NodeExecutionError(RunErrorCode.RETRIEVAL_FAILED, "知识库 ID 不合法") from exc


def _error_label(exc: Exception) -> str:
    """只记错误码或异常类名：异常消息里可能带内部地址（同检索执行详情的 error_label）。"""
    return exc.code if isinstance(exc, AppError) else type(exc).__name__


def _trace_summary(result: RetrievalResult) -> dict[str, Any]:
    return {key: value for key, value in result.trace.dump().items() if key not in _TRACE_DROPPED}


async def retrieve(
    ctx: NodeContext,
    *,
    kb_ids: Sequence[str],
    query: str,
    options: RetrievalOptions | None,
    history: Sequence[HistoryTurn] = (),
) -> Retrieved:
    """检索一次；没检索到时调 report_missed_query。检索服务抛的任何异常都算检索出错。"""
    detail: dict[str, Any] = {"query": query, "kb_ids": list(kb_ids)}
    if not kb_ids or not query.strip():
        return Retrieved(detail={**detail, "skipped": True})
    request = RetrievalRequest(
        kb_ids=_kb_uuids(kb_ids),
        query=query,
        options=options,
        attribution=run_attribution(ctx.meta, purpose=UsagePurpose.RETRIEVAL),
        principal=ctx.meta.principal,
        history=tuple((turn.query, turn.answer) for turn in history),
    )
    try:
        result = await ctx.retrieval.retrieve(request)
    except RunCancelledError:
        raise
    except Exception as exc:
        label = _error_label(exc)
        logger.warning("运行 %s 检索出错：%s", ctx.meta.run_id, label, exc_info=True)
        raise NodeExecutionError(RunErrorCode.RETRIEVAL_FAILED, f"检索出错（{label}）") from exc
    if not result.paragraphs:
        ctx.report_missed_query(tuple(kb_ids), query)
    detail.update(hits=len(result.paragraphs), trace=_trace_summary(result))
    return Retrieved(paragraphs=result.paragraphs, searched=True, detail=detail)
