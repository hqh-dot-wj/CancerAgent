"""Google Gemini 原生 REST 驱动（generateContent / streamGenerateContent / batchEmbedContents）。

核心优势：
- 无损保留并回传 Gemini 3/4 函数调用所需的 thoughtSignature；
- 原生支持 thinkingConfig 与区分 RETRIEVAL_QUERY / RETRIEVAL_DOCUMENT 的向量化 taskType。
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Sequence
from typing import Any, Literal

from app.core.utils.json_util import dumps_str, loads
from app.model_hub.adapters.base import (
    RawChatResult,
    RawEmbedResult,
    UpstreamConnection,
    classify_upstream_http_error,
    map_client_exception,
)
from app.model_hub.domain.enums import EmbedInputKind, ProtocolKind
from app.model_hub.domain.ir import (
    ChatRequest,
    ChatStreamEvent,
    ContentPart,
    ImagePart,
    TextPart,
    ThinkingPart,
    TokenUsage,
    ToolCallPart,
    ToolResultPart,
)


def _build_gemini_body(request: ChatRequest) -> dict[str, Any]:
    system_parts: list[dict[str, Any]] = []
    contents: list[dict[str, Any]] = []

    for msg in request.messages:
        if msg.role == "system":
            for part in msg.parts:
                if isinstance(part, TextPart) and part.text:
                    system_parts.append({"text": part.text})
            continue

        role = "model" if msg.role == "assistant" else "user"
        g_parts: list[dict[str, Any]] = []
        for part in msg.parts:
            if isinstance(part, TextPart) and part.text:
                g_parts.append({"text": part.text})
            elif isinstance(part, ImagePart) and part.base64_data:
                g_parts.append(
                    {
                        "inlineData": {
                            "mimeType": part.mime_type,
                            "data": part.base64_data,
                        }
                    }
                )
            elif isinstance(part, ThinkingPart):
                if part.provider_protocol == ProtocolKind.GEMINI_NATIVE.value:
                    t_part: dict[str, Any] = {"text": part.text, "thought": True}
                    if part.signature:
                        t_part["thoughtSignature"] = part.signature
                    g_parts.append(t_part)
            elif isinstance(part, ToolCallPart):
                try:
                    args_obj = loads(part.arguments_json)
                except Exception:
                    args_obj = {}
                fc_part: dict[str, Any] = {"functionCall": {"name": part.name, "args": args_obj}}
                if part.thought_signature:
                    fc_part["thoughtSignature"] = part.thought_signature
                g_parts.append(fc_part)
            elif isinstance(part, ToolResultPart):
                try:
                    resp_obj = loads(part.content)
                    if not isinstance(resp_obj, dict):
                        resp_obj = {"result": resp_obj}
                except Exception:
                    resp_obj = {"result": part.content}
                g_parts.append(
                    {"functionResponse": {"name": part.name or "tool", "response": resp_obj}}
                )

        if g_parts:
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].extend(g_parts)
            else:
                contents.append({"role": role, "parts": g_parts})

    body: dict[str, Any] = {"contents": contents}
    if system_parts:
        body["systemInstruction"] = {"parts": system_parts}

    gen_cfg: dict[str, Any] = {}
    if request.temperature is not None:
        gen_cfg["temperature"] = request.temperature
    if request.top_p is not None:
        gen_cfg["topP"] = request.top_p
    if request.max_output_tokens is not None:
        gen_cfg["maxOutputTokens"] = request.max_output_tokens
    if request.stop:
        gen_cfg["stopSequences"] = list(request.stop)
    if request.response_format.kind in {"json_object", "json_schema"}:
        gen_cfg["responseMimeType"] = "application/json"
        if request.response_format.json_schema is not None:
            gen_cfg["responseJsonSchema"] = request.response_format.json_schema

    if request.reasoning is not None:
        thinking_cfg: dict[str, Any] = {"includeThoughts": request.reasoning.enabled}
        if not request.reasoning.enabled:
            thinking_cfg["thinkingBudget"] = 0
        elif request.reasoning.budget_tokens is not None:
            thinking_cfg["thinkingBudget"] = request.reasoning.budget_tokens
        gen_cfg["thinkingConfig"] = thinking_cfg

    if gen_cfg:
        body["generationConfig"] = gen_cfg

    if request.tools:
        body["tools"] = [
            {
                "functionDeclarations": [
                    {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    }
                    for t in request.tools
                ]
            }
        ]
    return body


def _parse_gemini_usage(meta: dict[str, Any] | None) -> TokenUsage:
    if not meta:
        return TokenUsage(estimated=True)
    return TokenUsage(
        input_tokens=int(meta.get("promptTokenCount", 0) or 0),
        output_tokens=int(meta.get("candidatesTokenCount", 0) or 0),
        reasoning_tokens=int(meta.get("thoughtsTokenCount", 0) or 0),
        cached_input_tokens=int(meta.get("cachedContentTokenCount", 0) or 0),
    )


def _map_gemini_finish(
    raw: str | None, *, has_tools: bool
) -> Literal["stop", "tool_calls", "length", "content_filter", "unknown"]:
    if has_tools:
        return "tool_calls"
    if raw == "STOP":
        return "stop"
    if raw == "MAX_TOKENS":
        return "length"
    if raw in {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT"}:
        return "content_filter"
    return "unknown"


class GeminiNativeDriver:
    """Google Gemini 原生 REST 驱动。"""

    @staticmethod
    def _model_path(model_name: str) -> str:
        return model_name if model_name.startswith("models/") else f"models/{model_name}"

    async def complete(self, conn: UpstreamConnection, request: ChatRequest) -> RawChatResult:
        body = _build_gemini_body(request)
        path = f"/{self._model_path(conn.model_name)}:generateContent"
        try:
            dyn_headers = await conn.prepare_dynamic_headers("POST", path, json_body=body)
            async with conn.create_http_client() as client:
                resp = await client.request("POST", path, headers=dyn_headers, json_body=body)
        except Exception as exc:
            raise map_client_exception(exc) from exc

        if resp.status_code >= 400:
            raise classify_upstream_http_error(
                resp.status_code,
                resp.content,
                retry_after_header=resp.headers.get("retry-after"),
            )

        data = loads(resp.content)
        cand = (data.get("candidates") or [{}])[0]
        raw_parts = (cand.get("content") or {}).get("parts") or []

        parts: list[ContentPart] = []
        call_seq = 0
        for rp in raw_parts:
            sig = rp.get("thoughtSignature")
            if rp.get("thought") is True:
                parts.append(
                    ThinkingPart(
                        text=str(rp.get("text") or ""),
                        signature=sig,
                        provider_protocol=ProtocolKind.GEMINI_NATIVE.value,
                    )
                )
            elif "functionCall" in rp:
                fc = rp["functionCall"]
                call_seq += 1
                parts.append(
                    ToolCallPart(
                        id=str(fc.get("id") or f"gem_call_{call_seq}"),
                        name=str(fc.get("name") or ""),
                        arguments_json=dumps_str(fc.get("args") or {}),
                        thought_signature=sig,
                    )
                )
            elif "text" in rp:
                parts.append(TextPart(text=str(rp["text"])))

        has_tools = any(isinstance(p, ToolCallPart) for p in parts)
        return RawChatResult(
            parts=tuple(parts),
            finish_reason=_map_gemini_finish(cand.get("finishReason"), has_tools=has_tools),
            usage=_parse_gemini_usage(data.get("usageMetadata")),
        )

    async def stream(
        self,
        conn: UpstreamConnection,
        request: ChatRequest,
    ) -> AsyncIterator[ChatStreamEvent | RawChatResult]:
        body = _build_gemini_body(request)
        path = f"/{self._model_path(conn.model_name)}:streamGenerateContent?alt=sse"
        started = time.perf_counter()
        ttft_ms: float | None = None

        thought_chunks: list[str] = []
        thought_sig: str | None = None
        text_chunks: list[str] = []
        tool_calls: list[ToolCallPart] = []
        usage: TokenUsage = TokenUsage(estimated=True)
        raw_finish: str | None = None

        try:
            dyn_headers = await conn.prepare_dynamic_headers("POST", path, json_body=body)
            async with conn.create_http_client() as client:
                async for sse in client.stream_sse(
                    "POST",
                    path,
                    headers=dyn_headers,
                    json_body=body,
                ):
                    raw = sse.data.strip()
                    if not raw:
                        continue
                    chunk = loads(raw)
                    if chunk.get("usageMetadata"):
                        usage = _parse_gemini_usage(chunk["usageMetadata"])
                    cands = chunk.get("candidates") or []
                    if not cands:
                        continue
                    cand = cands[0]
                    if cand.get("finishReason"):
                        raw_finish = str(cand["finishReason"])
                    for rp in (cand.get("content") or {}).get("parts") or []:
                        if ttft_ms is None:
                            ttft_ms = round((time.perf_counter() - started) * 1000.0, 2)
                        sig = rp.get("thoughtSignature")
                        if rp.get("thought") is True:
                            tx = str(rp.get("text") or "")
                            if sig:
                                thought_sig = sig
                            if tx:
                                thought_chunks.append(tx)
                                yield ChatStreamEvent(
                                    kind="reasoning.delta",
                                    text_delta=tx,
                                    signature=sig,
                                )
                        elif "functionCall" in rp:
                            fc = rp["functionCall"]
                            tc = ToolCallPart(
                                id=str(fc.get("id") or f"gem_call_{len(tool_calls) + 1}"),
                                name=str(fc.get("name") or ""),
                                arguments_json=dumps_str(fc.get("args") or {}),
                                thought_signature=sig,
                            )
                            tool_calls.append(tc)
                            yield ChatStreamEvent(kind="tool_call.done", tool_call=tc)
                        elif "text" in rp:
                            tx = str(rp["text"])
                            if tx:
                                text_chunks.append(tx)
                                yield ChatStreamEvent(kind="text.delta", text_delta=tx)
        except Exception as exc:
            raise map_client_exception(exc) from exc

        parts: list[ContentPart] = []
        if thought_chunks or thought_sig:
            parts.append(
                ThinkingPart(
                    text="".join(thought_chunks),
                    signature=thought_sig,
                    provider_protocol=ProtocolKind.GEMINI_NATIVE.value,
                )
            )
        if text_chunks:
            parts.append(TextPart(text="".join(text_chunks)))
        parts.extend(tool_calls)

        yield RawChatResult(
            parts=tuple(parts),
            finish_reason=_map_gemini_finish(raw_finish, has_tools=bool(tool_calls)),
            usage=usage,
            ttft_ms=ttft_ms,
        )

    async def embed(
        self,
        conn: UpstreamConnection,
        texts: Sequence[str],
        *,
        dims: int | None,
        input_kind: EmbedInputKind,
    ) -> RawEmbedResult:
        model_ref = self._model_path(conn.model_name)
        task_type = (
            "RETRIEVAL_QUERY" if input_kind == EmbedInputKind.QUERY else "RETRIEVAL_DOCUMENT"
        )
        # 不给维度时不传，模型按原生维度返回
        size: dict[str, int] = {} if dims is None else {"outputDimensionality": dims}
        body = {
            "requests": [
                {
                    "model": model_ref,
                    "content": {"parts": [{"text": text}]},
                    "taskType": task_type,
                    **size,
                }
                for text in texts
            ]
        }
        embed_path = f"/{model_ref}:batchEmbedContents"
        try:
            dyn_headers = await conn.prepare_dynamic_headers("POST", embed_path, json_body=body)
            async with conn.create_http_client() as client:
                resp = await client.request(
                    "POST",
                    embed_path,
                    headers=dyn_headers,
                    json_body=body,
                )
        except Exception as exc:
            raise map_client_exception(exc) from exc

        if resp.status_code >= 400:
            raise classify_upstream_http_error(
                resp.status_code,
                resp.content,
                retry_after_header=resp.headers.get("retry-after"),
            )

        data = loads(resp.content)
        embeddings = data.get("embeddings") or []
        vectors = tuple(tuple(float(v) for v in (e.get("values") or [])) for e in embeddings)
        return RawEmbedResult(vectors=vectors, usage=TokenUsage(estimated=True))
