"""OpenAI 兼容协议族驱动（覆盖 OpenAI / Qwen / DeepSeek / GLM / vLLM / SGLang / Ollama / TEI）。"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Sequence
from typing import Any, Literal

from app.core.utils.json_util import loads
from app.model_hub.adapters.base import (
    RawChatResult,
    RawEmbedResult,
    ToolCallStreamAccumulator,
    UpstreamConnection,
    classify_upstream_http_error,
    map_client_exception,
)
from app.model_hub.domain.enums import DialectKind, EmbedInputKind, ProtocolKind
from app.model_hub.domain.ir import (
    CanonicalMessage,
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


def _convert_messages(
    messages: Sequence[CanonicalMessage], dialect: DialectKind
) -> list[dict[str, Any]]:
    payload_msgs: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "tool":
            for part in msg.parts:
                if isinstance(part, ToolResultPart):
                    payload_msgs.append(
                        {
                            "role": "tool",
                            "tool_call_id": part.tool_call_id,
                            "content": part.content,
                        }
                    )
            continue

        text_segments: list[str] = []
        image_parts: list[ImagePart] = []
        tool_calls: list[dict[str, Any]] = []
        reasoning_segments: list[str] = []

        for part in msg.parts:
            if isinstance(part, TextPart):
                text_segments.append(part.text)
            elif isinstance(part, ImagePart):
                image_parts.append(part)
            elif isinstance(part, ThinkingPart):
                reasoning_segments.append(part.text)
            elif isinstance(part, ToolCallPart):
                tool_calls.append(
                    {
                        "id": part.id,
                        "type": "function",
                        "function": {
                            "name": part.name,
                            "arguments": part.arguments_json,
                        },
                    }
                )

        joined_text = "".join(text_segments)
        entry: dict[str, Any] = {"role": msg.role}

        if image_parts:
            content_blocks: list[dict[str, Any]] = []
            if joined_text:
                content_blocks.append({"type": "text", "text": joined_text})
            for img in image_parts:
                url = (
                    f"data:{img.mime_type};base64,{img.base64_data}"
                    if img.base64_data
                    else (img.url or "")
                )
                content_blocks.append({"type": "image_url", "image_url": {"url": url}})
            entry["content"] = content_blocks
        else:
            entry["content"] = joined_text if (joined_text or not tool_calls) else None

        if tool_calls:
            entry["tool_calls"] = tool_calls

        # DeepSeek / Qwen 在同一轮工具调用时可接受历史 assistant 消息附带 reasoning_content
        if (
            msg.role == "assistant"
            and reasoning_segments
            and dialect in {DialectKind.QWEN, DialectKind.GLM, DialectKind.VLLM, DialectKind.SGLANG}
        ):
            entry["reasoning_content"] = "".join(reasoning_segments)

        payload_msgs.append(entry)
    return payload_msgs


def _build_chat_body(
    conn: UpstreamConnection,
    request: ChatRequest,
    *,
    stream: bool,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": conn.model_name,
        "messages": _convert_messages(request.messages, conn.dialect),
        "stream": stream,
    }
    if stream and conn.dialect not in {DialectKind.OLLAMA, DialectKind.TEI}:
        body["stream_options"] = {"include_usage": True}

    if request.temperature is not None:
        body["temperature"] = request.temperature
    if request.top_p is not None:
        body["top_p"] = request.top_p
    if request.max_output_tokens is not None:
        if conn.dialect == DialectKind.OPENAI_REASONING:
            body["max_completion_tokens"] = request.max_output_tokens
        else:
            body["max_tokens"] = request.max_output_tokens
    if request.stop:
        body["stop"] = list(request.stop)

    if request.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema,
                    **({"strict": True} if t.strict else {}),
                },
            }
            for t in request.tools
        ]
        body["tool_choice"] = request.tool_choice

    if request.reasoning is not None:
        if conn.dialect == DialectKind.OPENAI_REASONING and request.reasoning.enabled:
            effort_map = {
                "minimal": "low",
                "low": "low",
                "medium": "medium",
                "high": "high",
                "xhigh": "high",
            }
            body["reasoning_effort"] = effort_map.get(request.reasoning.effort.value, "medium")
        elif conn.dialect == DialectKind.QWEN:
            body["enable_thinking"] = request.reasoning.enabled
            if request.reasoning.budget_tokens:
                body["thinking_budget"] = request.reasoning.budget_tokens
        elif conn.dialect == DialectKind.GLM:
            body["thinking"] = {"type": "enabled" if request.reasoning.enabled else "disabled"}
        elif conn.dialect in {DialectKind.VLLM, DialectKind.SGLANG}:
            body["chat_template_kwargs"] = {"enable_thinking": request.reasoning.enabled}

    if request.response_format.kind == "json_object":
        body["response_format"] = {"type": "json_object"}
    elif (
        request.response_format.kind == "json_schema"
        and request.response_format.json_schema is not None
    ):
        if conn.dialect == DialectKind.SGLANG:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": request.response_format.schema_name,
                    "schema": request.response_format.json_schema,
                },
            }
        else:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": request.response_format.schema_name,
                    "strict": True,
                    "schema": request.response_format.json_schema,
                },
            }

    if request.extra_params:
        body.update(request.extra_params)
    return body


def _parse_finish_reason(
    raw: str | None,
) -> Literal["stop", "tool_calls", "length", "content_filter", "unknown"]:
    if raw in {"stop", "eos"}:
        return "stop"
    if raw in {"tool_calls", "function_call"}:
        return "tool_calls"
    if raw == "length":
        return "length"
    if raw in {"content_filter", "sensitive"}:
        return "content_filter"
    return "unknown"


def _parse_usage(raw_usage: dict[str, Any] | None) -> TokenUsage | None:
    if not raw_usage:
        return None
    prompt_tokens = int(raw_usage.get("prompt_tokens", 0) or 0)
    completion_tokens = int(raw_usage.get("completion_tokens", 0) or 0)

    comp_details = raw_usage.get("completion_tokens_details") or {}
    reasoning_tokens = int(
        comp_details.get("reasoning_tokens", raw_usage.get("reasoning_tokens", 0)) or 0
    )
    prompt_details = raw_usage.get("prompt_tokens_details") or {}
    cached_tokens = int(
        prompt_details.get("cached_tokens", raw_usage.get("prompt_cache_hit_tokens", 0)) or 0
    )

    # completion_tokens 通常已含 reasoning_tokens，拆分为纯输出 + 思考避免重复计费
    pure_output = (
        max(0, completion_tokens - reasoning_tokens)
        if completion_tokens >= reasoning_tokens and reasoning_tokens > 0
        else completion_tokens
    )
    return TokenUsage(
        input_tokens=prompt_tokens,
        output_tokens=pure_output,
        reasoning_tokens=reasoning_tokens,
        cached_input_tokens=cached_tokens,
    )


class OpenAICompatDriver:
    """OpenAI 兼容 Chat & Embedding 统一驱动。"""

    async def complete(self, conn: UpstreamConnection, request: ChatRequest) -> RawChatResult:
        body = _build_chat_body(conn, request, stream=False)
        path = conn.resolve_endpoint_path("/chat/completions")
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
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}

        parts: list[ContentPart] = []
        reasoning = msg.get("reasoning_content") or msg.get("reasoning")
        if isinstance(reasoning, str) and reasoning:
            parts.append(
                ThinkingPart(text=reasoning, provider_protocol=ProtocolKind.OPENAI_COMPAT.value)
            )

        content = msg.get("content")
        if isinstance(content, str) and content:
            parts.append(TextPart(text=content))

        for idx, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            parts.append(
                ToolCallPart(
                    id=str(tc.get("id") or f"call_{idx}"),
                    name=str(fn.get("name") or ""),
                    arguments_json=str(fn.get("arguments") or "{}"),
                )
            )

        finish = _parse_finish_reason(choice.get("finish_reason"))
        if any(isinstance(p, ToolCallPart) for p in parts) and finish == "unknown":
            finish = "tool_calls"

        usage = _parse_usage(data.get("usage")) or TokenUsage(estimated=True)
        return RawChatResult(parts=tuple(parts), finish_reason=finish, usage=usage)

    async def stream(
        self,
        conn: UpstreamConnection,
        request: ChatRequest,
    ) -> AsyncIterator[ChatStreamEvent | RawChatResult]:
        body = _build_chat_body(conn, request, stream=True)
        started = time.perf_counter()
        ttft_ms: float | None = None
        reasoning_chunks: list[str] = []
        text_chunks: list[str] = []
        tool_acc = ToolCallStreamAccumulator()
        usage: TokenUsage | None = None
        finish_reason: Literal["stop", "tool_calls", "length", "content_filter", "unknown"] = (
            "unknown"
        )

        path = conn.resolve_endpoint_path("/chat/completions")
        try:
            dyn_headers = await conn.prepare_dynamic_headers("POST", path, json_body=body)
            async with conn.create_http_client() as client:
                async for sse in client.stream_sse(
                    "POST",
                    path,
                    headers=dyn_headers,
                    json_body=body,
                ):
                    raw_data = sse.data.strip()
                    if not raw_data or raw_data == "[DONE]":
                        continue
                    chunk = loads(raw_data)
                    if chunk.get("usage"):
                        usage = _parse_usage(chunk["usage"])

                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    if choice.get("finish_reason"):
                        finish_reason = _parse_finish_reason(choice["finish_reason"])

                    delta = choice.get("delta") or {}
                    r_delta = delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(r_delta, str) and r_delta:
                        if ttft_ms is None:
                            ttft_ms = round((time.perf_counter() - started) * 1000.0, 2)
                        reasoning_chunks.append(r_delta)
                        yield ChatStreamEvent(kind="reasoning.delta", text_delta=r_delta)

                    c_delta = delta.get("content")
                    if isinstance(c_delta, str) and c_delta:
                        if ttft_ms is None:
                            ttft_ms = round((time.perf_counter() - started) * 1000.0, 2)
                        text_chunks.append(c_delta)
                        yield ChatStreamEvent(kind="text.delta", text_delta=c_delta)

                    for tc in delta.get("tool_calls") or []:
                        if ttft_ms is None:
                            ttft_ms = round((time.perf_counter() - started) * 1000.0, 2)
                        idx = int(tc.get("index", 0))
                        fn = tc.get("function") or {}
                        arg_frag = fn.get("arguments")
                        tool_acc.feed(
                            idx,
                            call_id=tc.get("id"),
                            name=fn.get("name"),
                            arguments_delta=arg_frag,
                        )
                        if arg_frag:
                            yield ChatStreamEvent(
                                kind="tool_call.delta",
                                text_delta=str(arg_frag),
                                tool_call_index=idx,
                            )
        except Exception as exc:
            raise map_client_exception(exc) from exc

        completed_tools = tool_acc.finalize()
        for tc_part in completed_tools:
            yield ChatStreamEvent(kind="tool_call.done", tool_call=tc_part)

        parts: list[ContentPart] = []
        if reasoning_chunks:
            parts.append(
                ThinkingPart(
                    text="".join(reasoning_chunks),
                    provider_protocol=ProtocolKind.OPENAI_COMPAT.value,
                )
            )
        if text_chunks:
            parts.append(TextPart(text="".join(text_chunks)))
        parts.extend(completed_tools)

        if completed_tools and finish_reason in {"unknown", "stop"}:
            finish_reason = "tool_calls"
        elif finish_reason == "unknown":
            finish_reason = "stop"

        yield RawChatResult(
            parts=tuple(parts),
            finish_reason=finish_reason,
            usage=usage or TokenUsage(estimated=True),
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
        body: dict[str, Any] = {
            "model": conn.model_name,
            "input": list(texts),
        }
        if conn.dialect not in {DialectKind.OLLAMA, DialectKind.TEI}:
            # 不给维度时不传，模型按原生维度返回（连通测试用它探出真实维度）
            if dims is not None:
                body["dimensions"] = dims
            body["encoding_format"] = "float"
        if conn.dialect == DialectKind.QWEN:
            body["text_type"] = "query" if input_kind == EmbedInputKind.QUERY else "document"

        path = conn.resolve_endpoint_path("/embeddings")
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
        items = sorted(data.get("data") or [], key=lambda x: int(x.get("index", 0)))
        vectors = tuple(tuple(float(v) for v in item["embedding"]) for item in items)
        usage = _parse_usage(data.get("usage")) or TokenUsage(estimated=True)
        return RawEmbedResult(vectors=vectors, usage=usage)
