"""新一代 OpenAI Responses API (/v1/responses) 原生协议驱动。

解决同一 OpenAI / Azure OpenAI 供应商下代际协议分化问题：
- 原生支持 instructions、input 项数组（input_text / input_image / function_call）；
- 原生支持有状态续聊 previous_response_id 与 upstream_response_id 回传；
- 原生支持 reasoning={effort, summary} 与 text.format Structured Outputs；
- 原生解析 Responses SSE 流（output_text / reasoning_summary_text / function_call_arguments）。
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any, Literal

from app.core.utils.json_util import loads
from app.model_hub.adapters.base import (
    RawChatResult,
    ToolCallStreamAccumulator,
    UpstreamConnection,
    classify_upstream_http_error,
    map_client_exception,
)
from app.model_hub.domain.enums import ProtocolKind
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


def _build_responses_body(
    conn: UpstreamConnection,
    request: ChatRequest,
    *,
    stream: bool,
) -> dict[str, Any]:
    instructions_segments: list[str] = []
    input_items: list[dict[str, Any]] = []

    for msg in request.messages:
        if msg.role == "system":
            for part in msg.parts:
                if isinstance(part, TextPart) and part.text:
                    instructions_segments.append(part.text)
            continue

        if msg.role == "tool":
            for part in msg.parts:
                if isinstance(part, ToolResultPart):
                    input_items.append(
                        {
                            "type": "function_call_output",
                            "call_id": part.tool_call_id,
                            "output": part.content,
                        }
                    )
            continue

        content_blocks: list[dict[str, Any]] = []
        text_type = "output_text" if msg.role == "assistant" else "input_text"
        for part in msg.parts:
            if isinstance(part, TextPart) and part.text:
                content_blocks.append({"type": text_type, "text": part.text})
            elif isinstance(part, ImagePart):
                img_url = (
                    f"data:{part.mime_type};base64,{part.base64_data}"
                    if part.base64_data
                    else (part.url or "")
                )
                if img_url:
                    content_blocks.append({"type": "input_image", "image_url": img_url})
            elif isinstance(part, ToolCallPart):
                if content_blocks:
                    input_items.append(
                        {
                            "type": "message",
                            "role": msg.role,
                            "content": list(content_blocks),
                        }
                    )
                    content_blocks.clear()
                input_items.append(
                    {
                        "type": "function_call",
                        "call_id": part.id,
                        "name": part.name,
                        "arguments": part.arguments_json,
                    }
                )

        if content_blocks:
            input_items.append(
                {
                    "type": "message",
                    "role": msg.role,
                    "content": content_blocks,
                }
            )

    body: dict[str, Any] = {
        "model": conn.model_name,
        "input": input_items,
        "stream": stream,
    }
    if instructions_segments:
        body["instructions"] = "\n\n".join(instructions_segments)
    if request.previous_response_id:
        body["previous_response_id"] = request.previous_response_id
    if request.temperature is not None:
        body["temperature"] = request.temperature
    if request.top_p is not None:
        body["top_p"] = request.top_p
    if request.max_output_tokens is not None:
        body["max_output_tokens"] = request.max_output_tokens

    if request.tools:
        body["tools"] = [
            {
                "type": "function",
                "name": t.name,
                "description": t.description,
                "parameters": t.input_schema,
                **({"strict": True} if t.strict else {}),
            }
            for t in request.tools
        ]
        body["tool_choice"] = request.tool_choice

    if request.reasoning is not None and request.reasoning.enabled:
        effort_map = {
            "minimal": "low",
            "low": "low",
            "medium": "medium",
            "high": "high",
            "xhigh": "high",
        }
        body["reasoning"] = {
            "effort": effort_map.get(request.reasoning.effort.value, "medium"),
            "summary": "auto",
        }

    if request.response_format.kind == "json_object":
        body["text"] = {"format": {"type": "json_object"}}
    elif (
        request.response_format.kind == "json_schema"
        and request.response_format.json_schema is not None
    ):
        body["text"] = {
            "format": {
                "type": "json_schema",
                "name": request.response_format.schema_name,
                "schema": request.response_format.json_schema,
                "strict": True,
            }
        }

    if request.extra_params:
        body.update(request.extra_params)
    return body


def _parse_responses_usage(raw_usage: dict[str, Any] | None) -> TokenUsage:
    if not raw_usage:
        return TokenUsage(estimated=True)
    in_tok = int(raw_usage.get("input_tokens", 0) or 0)
    out_tok = int(raw_usage.get("output_tokens", 0) or 0)
    in_details = raw_usage.get("input_tokens_details") or {}
    out_details = raw_usage.get("output_tokens_details") or {}
    cached_tok = int(in_details.get("cached_tokens", 0) or 0)
    reasoning_tok = int(out_details.get("reasoning_tokens", 0) or 0)
    pure_out = max(0, out_tok - reasoning_tok) if out_tok >= reasoning_tok else out_tok
    return TokenUsage(
        input_tokens=in_tok,
        output_tokens=pure_out,
        reasoning_tokens=reasoning_tok,
        cached_input_tokens=cached_tok,
    )


def _extract_output_parts(output_items: list[dict[str, Any]]) -> tuple[ContentPart, ...]:
    parts: list[ContentPart] = []
    for idx, item in enumerate(output_items):
        itype = item.get("type")
        if itype == "reasoning":
            summaries = item.get("summary") or []
            r_text = "".join(str(s.get("text") or "") for s in summaries if isinstance(s, dict))
            if r_text:
                parts.append(
                    ThinkingPart(
                        text=r_text,
                        provider_protocol=ProtocolKind.OPENAI_RESPONSES.value,
                    )
                )
        elif itype == "message":
            for blk in item.get("content") or []:
                if blk.get("type") in {"output_text", "text"} and blk.get("text"):
                    parts.append(TextPart(text=str(blk["text"])))
        elif itype == "function_call":
            parts.append(
                ToolCallPart(
                    id=str(item.get("call_id") or item.get("id") or f"resp_call_{idx}"),
                    name=str(item.get("name") or ""),
                    arguments_json=str(item.get("arguments") or "{}"),
                )
            )
    return tuple(parts)


class OpenAIResponsesDriver:
    """新一代 OpenAI /v1/responses 原生驱动（兼容同步与 SSE 流式）。"""

    async def complete(self, conn: UpstreamConnection, request: ChatRequest) -> RawChatResult:
        body = _build_responses_body(conn, request, stream=False)
        path = conn.resolve_endpoint_path("/responses")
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
        parts = _extract_output_parts(data.get("output") or [])
        has_tools = any(isinstance(p, ToolCallPart) for p in parts)
        status_str = str(data.get("status") or "completed")
        incomplete = (data.get("incomplete_details") or {}).get("reason")
        finish: Literal["stop", "tool_calls", "length", "content_filter", "unknown"] = "stop"
        if has_tools:
            finish = "tool_calls"
        elif status_str == "incomplete" and incomplete == "max_output_tokens":
            finish = "length"
        elif status_str == "incomplete" and incomplete == "content_filter":
            finish = "content_filter"

        return RawChatResult(
            parts=parts,
            finish_reason=finish,
            usage=_parse_responses_usage(data.get("usage")),
            upstream_response_id=data.get("id"),
        )

    async def stream(
        self,
        conn: UpstreamConnection,
        request: ChatRequest,
    ) -> AsyncIterator[ChatStreamEvent | RawChatResult]:
        body = _build_responses_body(conn, request, stream=True)
        path = conn.resolve_endpoint_path("/responses")
        started = time.perf_counter()
        ttft_ms: float | None = None

        reasoning_chunks: list[str] = []
        text_chunks: list[str] = []
        tool_acc = ToolCallStreamAccumulator()
        output_idx_to_tool_idx: dict[int, int] = {}
        next_tool_idx = 0
        usage: TokenUsage = TokenUsage(estimated=True)
        resp_id: str | None = None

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
                    if not raw or raw == "[DONE]":
                        continue
                    ev = loads(raw)
                    etype = str(ev.get("type") or sse.event)

                    if etype == "response.created":
                        resp_id = (ev.get("response") or {}).get("id")
                    elif etype == "response.output_item.added":
                        out_idx = int(ev.get("output_index", 0))
                        item = ev.get("item") or {}
                        if item.get("type") == "function_call":
                            t_idx = next_tool_idx
                            next_tool_idx += 1
                            output_idx_to_tool_idx[out_idx] = t_idx
                            tool_acc.feed(
                                t_idx,
                                call_id=item.get("call_id") or item.get("id"),
                                name=item.get("name"),
                            )
                    elif etype in {
                        "response.reasoning_summary_text.delta",
                        "response.reasoning_text.delta",
                    }:
                        r_delta = str(ev.get("delta") or "")
                        if r_delta:
                            if ttft_ms is None:
                                ttft_ms = round((time.perf_counter() - started) * 1000.0, 2)
                            reasoning_chunks.append(r_delta)
                            yield ChatStreamEvent(kind="reasoning.delta", text_delta=r_delta)
                    elif etype == "response.output_text.delta":
                        t_delta = str(ev.get("delta") or "")
                        if t_delta:
                            if ttft_ms is None:
                                ttft_ms = round((time.perf_counter() - started) * 1000.0, 2)
                            text_chunks.append(t_delta)
                            yield ChatStreamEvent(kind="text.delta", text_delta=t_delta)
                    elif etype == "response.function_call_arguments.delta":
                        if ttft_ms is None:
                            ttft_ms = round((time.perf_counter() - started) * 1000.0, 2)
                        out_idx = int(ev.get("output_index", 0))
                        t_idx = output_idx_to_tool_idx.get(out_idx, 0)
                        a_delta = str(ev.get("delta") or "")
                        tool_acc.feed(t_idx, arguments_delta=a_delta)
                        if a_delta:
                            yield ChatStreamEvent(
                                kind="tool_call.delta",
                                text_delta=a_delta,
                                tool_call_index=t_idx,
                            )
                    elif etype == "response.completed":
                        resp_obj = ev.get("response") or {}
                        resp_id = resp_obj.get("id") or resp_id
                        if resp_obj.get("usage"):
                            usage = _parse_responses_usage(resp_obj["usage"])
        except Exception as exc:
            raise map_client_exception(exc) from exc

        completed_tools = tool_acc.finalize()
        for tc in completed_tools:
            yield ChatStreamEvent(kind="tool_call.done", tool_call=tc)

        parts: list[ContentPart] = []
        if reasoning_chunks:
            parts.append(
                ThinkingPart(
                    text="".join(reasoning_chunks),
                    provider_protocol=ProtocolKind.OPENAI_RESPONSES.value,
                )
            )
        if text_chunks:
            parts.append(TextPart(text="".join(text_chunks)))
        parts.extend(completed_tools)

        yield RawChatResult(
            parts=tuple(parts),
            finish_reason="tool_calls" if completed_tools else "stop",
            usage=usage,
            ttft_ms=ttft_ms,
            upstream_response_id=resp_id,
        )
