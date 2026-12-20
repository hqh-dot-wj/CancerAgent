"""Anthropic Claude 原生 Messages API (/v1/messages) 驱动。

特性支持：
- 顶层 system 数组与 cache_control (Prompt Caching)；
- Extended Thinking（thinking + signature 多轮工具调用原样保真回传，跨协议历史自动降级为文本）；
- tool_use / tool_result 块转换；
- 分段流式事件（message_start -> content_block_start/delta/stop -> message_delta）与 Token 汇总。
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any, Literal

from app.core.utils.json_util import dumps_str, loads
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


def _build_anthropic_body(request: ChatRequest, model_name: str, *, stream: bool) -> dict[str, Any]:
    system_blocks: list[dict[str, Any]] = []
    conv_messages: list[dict[str, Any]] = []

    for msg in request.messages:
        if msg.role == "system":
            for part in msg.parts:
                if isinstance(part, TextPart) and part.text:
                    blk: dict[str, Any] = {"type": "text", "text": part.text}
                    if part.cache_ephemeral:
                        blk["cache_control"] = {"type": "ephemeral"}
                    system_blocks.append(blk)
            continue

        role = "user" if msg.role in {"user", "tool"} else "assistant"
        blocks: list[dict[str, Any]] = []
        for part in msg.parts:
            if isinstance(part, TextPart) and part.text:
                blk = {"type": "text", "text": part.text}
                if part.cache_ephemeral:
                    blk["cache_control"] = {"type": "ephemeral"}
                blocks.append(blk)
            elif isinstance(part, ImagePart):
                if part.base64_data:
                    blocks.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": part.mime_type,
                                "data": part.base64_data,
                            },
                        }
                    )
                elif part.url:
                    blocks.append(
                        {
                            "type": "image",
                            "source": {"type": "url", "url": part.url},
                        }
                    )
            elif isinstance(part, ThinkingPart):
                # 仅当带有 Claude 原生 signature 时才作为 thinking block 原样带回，否则跳过防 400
                if (
                    part.signature
                    and part.provider_protocol == ProtocolKind.ANTHROPIC_MESSAGES.value
                ):
                    blocks.append(
                        {
                            "type": "thinking",
                            "thinking": part.text,
                            "signature": part.signature,
                        }
                    )
            elif isinstance(part, ToolCallPart):
                try:
                    parsed_input = loads(part.arguments_json)
                except Exception:
                    parsed_input = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": part.id,
                        "name": part.name,
                        "input": parsed_input,
                    }
                )
            elif isinstance(part, ToolResultPart):
                blocks.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": part.tool_call_id,
                        "content": part.content,
                        **({"is_error": True} if part.is_error else {}),
                    }
                )

        if blocks:
            # 连续相同角色消息自动合并（满足 Claude 严格交替规则）
            if conv_messages and conv_messages[-1]["role"] == role:
                conv_messages[-1]["content"].extend(blocks)
            else:
                conv_messages.append({"role": role, "content": blocks})

    max_tokens = request.max_output_tokens or 4096
    body: dict[str, Any] = {
        "model": model_name,
        "messages": conv_messages,
        "max_tokens": max_tokens,
        "stream": stream,
    }
    if system_blocks:
        body["system"] = system_blocks
    if request.temperature is not None:
        body["temperature"] = request.temperature
    if request.top_p is not None:
        body["top_p"] = request.top_p
    if request.stop:
        body["stop_sequences"] = list(request.stop)

    if request.tools:
        body["tools"] = [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": t.input_schema,
            }
            for t in request.tools
        ]
        if request.tool_choice == "required":
            body["tool_choice"] = {"type": "any"}
        elif request.tool_choice == "none":
            body["tool_choice"] = {"type": "none"}
        elif request.tool_choice not in {"auto", ""}:
            body["tool_choice"] = {"type": "tool", "name": request.tool_choice}

    if request.reasoning is not None and request.reasoning.enabled:
        budget = request.reasoning.budget_tokens or 2048
        if body["max_tokens"] <= budget:
            body["max_tokens"] = budget + 2048
        body["thinking"] = {"type": "enabled", "budget_tokens": budget}

    return body


def _map_stop_reason(
    raw: str | None,
) -> Literal["stop", "tool_calls", "length", "content_filter", "unknown"]:
    if raw in {"end_turn", "stop_sequence"}:
        return "stop"
    if raw == "tool_use":
        return "tool_calls"
    if raw == "max_tokens":
        return "length"
    if raw == "refusal":
        return "content_filter"
    return "unknown"


class AnthropicMessagesDriver:
    """Claude Messages API 原生驱动。"""

    async def complete(self, conn: UpstreamConnection, request: ChatRequest) -> RawChatResult:
        body = _build_anthropic_body(request, conn.model_name, stream=False)
        path = conn.resolve_endpoint_path("/messages")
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
        parts: list[ContentPart] = []
        for blk in data.get("content") or []:
            btype = blk.get("type")
            if btype == "thinking":
                parts.append(
                    ThinkingPart(
                        text=str(blk.get("thinking") or ""),
                        signature=blk.get("signature"),
                        provider_protocol=ProtocolKind.ANTHROPIC_MESSAGES.value,
                    )
                )
            elif btype == "text":
                parts.append(TextPart(text=str(blk.get("text") or "")))
            elif btype == "tool_use":
                parts.append(
                    ToolCallPart(
                        id=str(blk.get("id") or ""),
                        name=str(blk.get("name") or ""),
                        arguments_json=dumps_str(blk.get("input") or {}),
                    )
                )

        raw_u = data.get("usage") or {}
        cache_read = int(raw_u.get("cache_read_input_tokens", 0) or 0)
        cache_create = int(raw_u.get("cache_creation_input_tokens", 0) or 0)
        input_tokens = int(raw_u.get("input_tokens", 0) or 0) + cache_read + cache_create
        output_tokens = int(raw_u.get("output_tokens", 0) or 0)

        return RawChatResult(
            parts=tuple(parts),
            finish_reason=_map_stop_reason(data.get("stop_reason")),
            usage=TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_input_tokens=cache_read,
            ),
        )

    async def stream(
        self,
        conn: UpstreamConnection,
        request: ChatRequest,
    ) -> AsyncIterator[ChatStreamEvent | RawChatResult]:
        body = _build_anthropic_body(request, conn.model_name, stream=True)
        started = time.perf_counter()
        ttft_ms: float | None = None

        input_tokens = 0
        cached_tokens = 0
        output_tokens = 0
        stop_reason: str | None = None

        thinking_chunks: list[str] = []
        thinking_signature: str | None = None
        text_chunks: list[str] = []
        tool_acc = ToolCallStreamAccumulator()
        block_to_tool_idx: dict[int, int] = {}
        next_tool_idx = 0

        path = conn.resolve_endpoint_path("/messages")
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
                    ev = loads(raw)
                    etype = ev.get("type")

                    if etype == "message_start":
                        u = (ev.get("message") or {}).get("usage") or {}
                        cached_tokens = int(u.get("cache_read_input_tokens", 0) or 0)
                        cache_create = int(u.get("cache_creation_input_tokens", 0) or 0)
                        input_tokens = (
                            int(u.get("input_tokens", 0) or 0) + cached_tokens + cache_create
                        )
                    elif etype == "content_block_start":
                        blk_idx = int(ev.get("index", 0))
                        cblk = ev.get("content_block") or {}
                        if cblk.get("type") == "tool_use":
                            t_idx = next_tool_idx
                            next_tool_idx += 1
                            block_to_tool_idx[blk_idx] = t_idx
                            initial_input = cblk.get("input")
                            init_arg = (
                                json.dumps(initial_input, ensure_ascii=False)
                                if isinstance(initial_input, dict) and initial_input
                                else None
                            )
                            tool_acc.feed(
                                t_idx,
                                call_id=cblk.get("id"),
                                name=cblk.get("name"),
                                arguments_delta=init_arg,
                            )
                    elif etype == "content_block_delta":
                        if ttft_ms is None:
                            ttft_ms = round((time.perf_counter() - started) * 1000.0, 2)
                        blk_idx = int(ev.get("index", 0))
                        delta = ev.get("delta") or {}
                        dtype = delta.get("type")
                        if dtype == "thinking_delta":
                            td = str(delta.get("thinking") or "")
                            if td:
                                thinking_chunks.append(td)
                                yield ChatStreamEvent(kind="reasoning.delta", text_delta=td)
                        elif dtype == "signature_delta":
                            sig = str(delta.get("signature") or "")
                            if sig:
                                thinking_signature = (thinking_signature or "") + sig
                        elif dtype == "text_delta":
                            tx = str(delta.get("text") or "")
                            if tx:
                                text_chunks.append(tx)
                                yield ChatStreamEvent(kind="text.delta", text_delta=tx)
                        elif dtype == "input_json_delta":
                            pjson = str(delta.get("partial_json") or "")
                            t_idx = block_to_tool_idx.get(blk_idx, 0)
                            tool_acc.feed(t_idx, arguments_delta=pjson)
                            if pjson:
                                yield ChatStreamEvent(
                                    kind="tool_call.delta",
                                    text_delta=pjson,
                                    tool_call_index=t_idx,
                                )
                    elif etype == "message_delta":
                        d = ev.get("delta") or {}
                        if d.get("stop_reason"):
                            stop_reason = str(d["stop_reason"])
                        u = ev.get("usage") or {}
                        if u.get("output_tokens") is not None:
                            output_tokens = int(u["output_tokens"])
        except Exception as exc:
            raise map_client_exception(exc) from exc

        completed_tools = tool_acc.finalize()
        for tc in completed_tools:
            yield ChatStreamEvent(kind="tool_call.done", tool_call=tc)

        parts: list[ContentPart] = []
        if thinking_chunks or thinking_signature:
            parts.append(
                ThinkingPart(
                    text="".join(thinking_chunks),
                    signature=thinking_signature,
                    provider_protocol=ProtocolKind.ANTHROPIC_MESSAGES.value,
                )
            )
        if text_chunks:
            parts.append(TextPart(text="".join(text_chunks)))
        parts.extend(completed_tools)

        yield RawChatResult(
            parts=tuple(parts),
            finish_reason=_map_stop_reason(stop_reason),
            usage=TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_input_tokens=cached_tokens,
            ),
            ttft_ms=ttft_ms,
        )
