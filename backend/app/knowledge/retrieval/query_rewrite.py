"""轻量云 API 驱动的检索前查询理解：多轮指代消解与复合对比子问题拆解。

未开启 rewrite_query 或未指定模型时零开销直接返回 (query,)；
上游模型报错、超时或返回非预期文本时自动降级回原始 query，绝不阻塞检索主链路。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence

from app.knowledge.ports import ModelHubPort
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.text import TermTrie, expanded_query_lexemes
from app.model_hub.domain import (
    AttributionContext,
    CanonicalMessage,
    ChatRequest,
    ReasoningConfig,
    ResponseFormatConfig,
)

__all__ = ["MAX_SUB_QUERIES", "merged_query_terms", "resolve_search_queries"]

logger = logging.getLogger(__name__)

MAX_SUB_QUERIES = 3
MAX_HISTORY_TURNS = 4
REWRITE_MAX_TOKENS = 256
REWRITE_TEMPERATURE = 0.0
QUERY_ITEM_MAX_CHARS = 300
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


def _parse_queries(raw_text: str, fallback: str) -> tuple[str, ...]:
    cleaned = _CODE_FENCE.sub("", raw_text.strip()).strip()
    try:
        payload = json.loads(cleaned)
    except ValueError:
        return (fallback,)
    raw_list = payload.get("queries") if isinstance(payload, dict) else None
    if not isinstance(raw_list, list):
        return (fallback,)
    unique: dict[str, None] = {}
    for item in raw_list:
        text = str(item).strip()[:QUERY_ITEM_MAX_CHARS]
        if text:
            unique[text] = None
        if len(unique) >= MAX_SUB_QUERIES:
            break
    return tuple(unique) if unique else (fallback,)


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


async def resolve_search_queries(
    model_hub: ModelHubPort,
    *,
    query: str,
    history: Sequence[tuple[str, str]],
    options: RetrievalOptions | None,
    attribution: AttributionContext,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """返回 (实际用于召回的查询元组, 记入 trace.rewritten_queries 的改写结果)。"""
    if options is None or not options.rewrite_query or not options.query_model_or_route:
        return (query,), ()
    target = options.query_model_or_route.strip()
    if not target:
        return (query,), ()
    try:
        response = await model_hub.chat(
            ChatRequest(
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
        )
        queries = _parse_queries(response.text, query)
    except Exception:
        logger.warning("检索前查询改写调用失败，降级使用原问题", exc_info=True)
        return (query,), ()
    return queries, queries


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
