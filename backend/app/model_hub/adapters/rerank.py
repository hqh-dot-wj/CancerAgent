"""统一重排驱动（覆盖阿里云百炼 qwen3-rerank、智谱 GLM rerank、自建 TEI / vLLM、Cohere、Jina）。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.core.utils.json_util import loads
from app.model_hub.adapters.base import (
    RawRerankResult,
    UpstreamConnection,
    classify_upstream_http_error,
    map_client_exception,
)
from app.model_hub.domain.enums import DialectKind
from app.model_hub.domain.ir import RerankItem, TokenUsage


class CohereCompatRerankDriver:
    """兼容扁平 {model, query, documents, top_n} 契约的重排驱动。"""

    async def rerank(
        self,
        conn: UpstreamConnection,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None,
    ) -> RawRerankResult:
        target = conn.rerank_url or "/rerank"
        if conn.dialect == DialectKind.TEI:
            body: dict[str, Any] = {"query": query, "texts": list(documents)}
        else:
            body = {
                "model": conn.model_name,
                "query": query,
                "documents": list(documents),
            }
            if top_n is not None:
                body["top_n"] = top_n

        try:
            dyn_headers = await conn.prepare_dynamic_headers("POST", target, json_body=body)
            async with conn.create_http_client() as client:
                resp = await client.request("POST", target, headers=dyn_headers, json_body=body)
        except Exception as exc:
            raise map_client_exception(exc) from exc

        if resp.status_code >= 400:
            raise classify_upstream_http_error(
                resp.status_code,
                resp.content,
                retry_after_header=resp.headers.get("retry-after"),
            )

        parsed = loads(resp.content)
        # 自建 HuggingFace TEI 直接返回数组 [{"index": 0, "score": 0.9}, ...]
        if isinstance(parsed, list):
            items = [
                RerankItem(index=int(r["index"]), relevance_score=float(r.get("score", 0.0)))
                for r in parsed
            ]
            items.sort(key=lambda x: x.relevance_score, reverse=True)
            if top_n is not None:
                items = items[:top_n]
            return RawRerankResult(items=tuple(items), usage=TokenUsage(estimated=True))

        raw_results = parsed.get("results") or []
        items = [
            RerankItem(
                index=int(r["index"]),
                relevance_score=float(r.get("relevance_score", r.get("score", 0.0))),
            )
            for r in raw_results
        ]
        items.sort(key=lambda x: x.relevance_score, reverse=True)
        if top_n is not None:
            items = items[:top_n]

        # 兼容百炼 meta.billed_units 与智谱/Cohere usage 字段
        billed = ((parsed.get("meta") or {}).get("billed_units")) or {}
        usage_obj = parsed.get("usage") or {}
        in_tokens = int(
            billed.get(
                "input_tokens",
                usage_obj.get("prompt_tokens", usage_obj.get("total_tokens", 0)),
            )
            or 0
        )
        usage = TokenUsage(input_tokens=in_tokens) if in_tokens > 0 else TokenUsage(estimated=True)
        return RawRerankResult(items=tuple(items), usage=usage)
