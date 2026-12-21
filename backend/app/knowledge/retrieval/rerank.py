"""检索第 7 步：走网关重排（docs/design/knowledge-v1.md 第 8.2 节）。

文档文本是 embed_text(title_path, chunk.content)，查询和文档都按 token 估算截断到 3500。
失败时（包括超时）不抛错：返回空分数，调用方退回 RRF 的顺序，执行详情里记 degraded="error"。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass

from app.knowledge.ports import ModelHubPort
from app.knowledge.retrieval.trace import RerankTrace, error_label
from app.model_hub.catalog.tokenizer import estimate_text_tokens
from app.model_hub.domain import AttributionContext, RerankRequest

__all__ = ["DEGRADED_ERROR", "RERANK_MAX_TOKENS", "RerankOutcome", "call_rerank", "truncate_tokens"]

logger = logging.getLogger(__name__)

RERANK_MAX_TOKENS = 3500
DEGRADED_ERROR = "error"
MS_PER_SECOND = 1000.0


def truncate_tokens(text: str, limit: int = RERANK_MAX_TOKENS) -> str:
    """估算超出 limit 时，二分出估算不超过 limit 的最长前缀。"""
    if estimate_text_tokens(text) <= limit:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if estimate_text_tokens(text[:middle]) <= limit:
            low = middle
        else:
            high = middle - 1
    return text[:low]


@dataclass(frozen=True, slots=True)
class RerankOutcome:
    """scores 的键是 documents 里的下标；为 None 表示重排失败。"""

    scores: dict[int, float] | None
    trace: RerankTrace


async def call_rerank(
    model_hub: ModelHubPort,
    *,
    target: str,
    query: str,
    documents: Sequence[str],
    attribution: AttributionContext,
) -> RerankOutcome:
    request = RerankRequest(
        model_or_route=target,
        query=truncate_tokens(query),
        documents=tuple(truncate_tokens(document) for document in documents),
        attribution=attribution,
    )
    started = time.perf_counter()
    try:
        response = await model_hub.rerank(request)
    except Exception as exc:  # 重排是锦上添花：任何失败都退回 RRF 顺序，不让整次检索失败
        logger.warning("重排失败，退回 RRF 顺序：%s", target, exc_info=True)
        failed = RerankTrace(
            model_or_route=target,
            candidates=len(documents),
            ms=(time.perf_counter() - started) * MS_PER_SECOND,
            degraded=DEGRADED_ERROR,
            error=error_label(exc),
        )
        return RerankOutcome(scores=None, trace=failed)
    scores = {
        item.index: float(item.relevance_score)
        for item in response.items
        if 0 <= item.index < len(documents)
    }
    trace = RerankTrace(
        model_or_route=target,
        resolved_model=response.route_trace.resolved_model_name,
        candidates=len(documents),
        ms=(time.perf_counter() - started) * MS_PER_SECOND,
    )
    return RerankOutcome(scores=scores, trace=trace)
