"""轻量云 API 驱动的检索前查询理解：多轮指代消解与复合对比子问题拆解。

没开改写时零开销直接返回原问题；开了但没有模型（请求里和库上都没配）时不改写，记降级原因 no_model。
上游模型报错、超时或回包不合法时降级回原问题（rewritten 为空），原因记进执行详情，不阻塞检索主链路。
改写单独设超时（REWRITE_TIMEOUT_SECONDS）：网关的超时按对话场景定，改写挡在检索前面，要短得多。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass

from app.knowledge.ports import ModelHubPort
from app.knowledge.retrieval.trace import RewriteTrace, error_label
from app.knowledge.text import TermTrie, expanded_query_lexemes
from app.model_hub.domain import (
    AttributionContext,
    CanonicalMessage,
    ChatRequest,
    ReasoningConfig,
    ResponseFormatConfig,
)

__all__ = [
    "DEGRADED_ERROR",
    "DEGRADED_NO_MODEL",
    "DEGRADED_TIMEOUT",
    "INVALID_OUTPUT",
    "MAX_SUB_QUERIES",
    "REWRITE_TIMEOUT_SECONDS",
    "RewriteOutcome",
    "merged_query_terms",
    "resolve_search_queries",
]

logger = logging.getLogger(__name__)

MAX_SUB_QUERIES = 3
MAX_HISTORY_TURNS = 4
REWRITE_MAX_TOKENS = 256
REWRITE_TEMPERATURE = 0.0
QUERY_ITEM_MAX_CHARS = 300
REWRITE_TIMEOUT_SECONDS = 8.0
MS_PER_SECOND = 1000.0
# 降级原因（knowledge-admin-v2.md 第 3.5 节）；回包不是合法 JSON、或没有一条查询时记 INVALID_OUTPUT
DEGRADED_NO_MODEL = "no_model"
DEGRADED_TIMEOUT = "timeout"
DEGRADED_ERROR = "error"
INVALID_OUTPUT = "REWRITE_INVALID_OUTPUT"
_NO_THINKING = ReasoningConfig(enabled=False)
_CODE_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

_REWRITE_PROMPT = "\n".join(
    (
        "你是企业知识库的检索查询优化器。请将当前问题改写为适合搜索引擎检索的独立查询语句。",
        "规则：",
        "1. 若存在历史对话，请将「它」「那种情况」「试用期呢」等指代词补全为明确主题；",
        "2. 若当前问题是单一明确问题，只输出 1 条精准去噪的检索查询；",
        "3. 若包含对比或多个子问题（如对比 A 和 B 的违约金），拆解为最多 3 条独立子查询；",
        "4. 严禁编造假设答案，保留专有名词、型号与缩写；",
        '5. 只输出严格合法的 JSON 对象：{"queries": ["查询1"]}。',
    )
)


@dataclass(frozen=True, slots=True)
class RewriteOutcome:
    """queries 用于召回；rewritten 记进 trace.rewritten_queries，降级时为空。

    trace 为空表示没开改写。
    """

    queries: tuple[str, ...]
    rewritten: tuple[str, ...] = ()
    trace: RewriteTrace | None = None


def _parse_queries(raw_text: str) -> tuple[str, ...] | None:
    """回包不是合法 JSON、没有 queries 列表或列表里没有一条非空查询时返回 None。"""
    cleaned = _CODE_FENCE.sub("", raw_text.strip()).strip()
    try:
        payload = json.loads(cleaned)
    except ValueError:
        return None
    raw_list = payload.get("queries") if isinstance(payload, dict) else None
    if not isinstance(raw_list, list):
        return None
    unique: dict[str, None] = {}
    for item in raw_list:
        text = str(item).strip()[:QUERY_ITEM_MAX_CHARS]
        if text:
            unique[text] = None
        if len(unique) >= MAX_SUB_QUERIES:
            break
    return tuple(unique) or None


def _format_user_input(query: str, history: Sequence[tuple[str, str]]) -> str:
    safe_query = query.replace("</当前问题>", "")
    if not history:
        return f"<当前问题>\n{safe_query}\n</当前问题>"
    recent = history[-MAX_HISTORY_TURNS:]
    lines = [
        f"用户：{u.replace('</历史对话>', '')}\n助手：{a.replace('</历史对话>', '')}"
        for u, a in recent
    ]
    joined = "\n".join(lines)
    return f"<历史对话>\n{joined}\n</历史对话>\n<当前问题>\n{safe_query}\n</当前问题>"


def _rewrite_request(
    target: str, query: str, history: Sequence[tuple[str, str]], attribution: AttributionContext
) -> ChatRequest:
    return ChatRequest(
        model_or_route=target,
        messages=(
            CanonicalMessage.system(_REWRITE_PROMPT),
            CanonicalMessage.user(_format_user_input(query, history)),
        ),
        temperature=REWRITE_TEMPERATURE,
        max_output_tokens=REWRITE_MAX_TOKENS,
        response_format=ResponseFormatConfig(kind="json_object"),
        reasoning=_NO_THINKING,
        attribution=attribution,
    )


def _elapsed_ms(started: float) -> float:
    return (time.perf_counter() - started) * MS_PER_SECOND


async def resolve_search_queries(
    model_hub: ModelHubPort,
    *,
    query: str,
    history: Sequence[tuple[str, str]],
    enabled: bool,
    target: str | None,
    attribution: AttributionContext,
) -> RewriteOutcome:
    """enabled 是合并后的 rewrite_query；target 是请求里的、或库上配的改写模型。"""
    if not enabled:
        return RewriteOutcome(queries=(query,))
    model = (target or "").strip()
    if not model:
        return RewriteOutcome((query,), trace=RewriteTrace(None, degraded=DEGRADED_NO_MODEL))
    started = time.perf_counter()
    try:
        async with asyncio.timeout(REWRITE_TIMEOUT_SECONDS):
            response = await model_hub.chat(_rewrite_request(model, query, history, attribution))
    except TimeoutError:
        logger.warning("检索前查询改写超过 %s 秒，降级使用原问题", REWRITE_TIMEOUT_SECONDS)
        timed_out = RewriteTrace(model, ms=_elapsed_ms(started), degraded=DEGRADED_TIMEOUT)
        return RewriteOutcome((query,), trace=timed_out)
    except Exception as exc:  # 改写是锦上添花：任何失败都用原问题检索
        logger.warning("检索前查询改写调用失败，降级使用原问题", exc_info=True)
        failed = RewriteTrace(
            model, ms=_elapsed_ms(started), degraded=DEGRADED_ERROR, error=error_label(exc)
        )
        return RewriteOutcome((query,), trace=failed)
    resolved = response.route_trace.resolved_model_name
    trace = RewriteTrace(model, resolved_model=resolved, ms=_elapsed_ms(started))
    queries = _parse_queries(response.text)
    if queries is None:
        logger.warning("检索前查询改写回包不合法，降级使用原问题")
        invalid = RewriteTrace(
            model,
            resolved_model=resolved,
            ms=trace.ms,
            degraded=DEGRADED_ERROR,
            error=INVALID_OUTPUT,
        )
        return RewriteOutcome((query,), trace=invalid)
    return RewriteOutcome(queries=queries, rewritten=queries, trace=trace)


def merged_query_terms(
    queries: Sequence[str], trie: TermTrie
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """合并多子查询的基础分词与同义词展开词。"""
    base_dict: dict[str, None] = {}
    extra_dict: dict[str, None] = {}
    for q in queries:
        base, extra = expanded_query_lexemes(q, trie)
        for token in base:
            base_dict[token] = None
        for token in extra:
            if token not in base_dict:
                extra_dict[token] = None
    return tuple(base_dict), tuple(t for t in extra_dict if t not in base_dict)
