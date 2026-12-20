"""跨模型参数净化器与结构化输出优雅降级器。

解决跨厂商升降级时的真实兼容性痛点：
1. OpenAI 推理模型（o1/o3/o4）与 Claude 开启 Extended Thinking 时传 temperature/top_p 会报 400；
2. 降级到不支持 reasoning 的模型时自动剥离 reasoning 配置；
3. 请求要求 json_schema 严格输出，但目标自建/备用模型不支持原生 json_schema 时，
   自动降级为 json_object / 文本模式并将 JSON Schema 约束注入 system 提示词 + 提取 JSON 块。
"""

from __future__ import annotations

import dataclasses
import json
import re
from typing import Literal

from app.model_hub.domain.enums import DialectKind, ModelCapability, ProtocolKind
from app.model_hub.domain.ir import (
    CanonicalMessage,
    ChatRequest,
    ResponseFormatConfig,
    TextPart,
)

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*\}|\[.*\])\s*```", re.DOTALL)


def sanitize_chat_request_for_target(
    request: ChatRequest,
    *,
    capabilities: set[ModelCapability],
    protocol: ProtocolKind,
    dialect: DialectKind,
    default_params: dict[str, object] | None = None,
) -> ChatRequest:
    """按目标模型的真实能力集与协议方言净化请求参数，防止跨模型升降级触发 400。"""
    defaults = default_params or {}
    temperature = (
        request.temperature
        if request.temperature is not None
        else (
            float(defaults["temperature"])  # type: ignore[arg-type]
            if isinstance(defaults.get("temperature"), (int, float))
            else None
        )
    )
    top_p = (
        request.top_p
        if request.top_p is not None
        else (
            float(defaults["top_p"])  # type: ignore[arg-type]
            if isinstance(defaults.get("top_p"), (int, float))
            else None
        )
    )
    max_tokens = (
        request.max_output_tokens
        if request.max_output_tokens is not None
        else (
            int(defaults["max_output_tokens"])  # type: ignore[call-overload]
            if isinstance(defaults.get("max_output_tokens"), int)
            else None
        )
    )

    reasoning = request.reasoning
    if reasoning is not None and ModelCapability.REASONING not in capabilities:
        reasoning = None

    # OpenAI 推理方言、Responses API 推理或 Claude 开启 thinking 时，剥离 temperature / top_p 防 400
    thinking_active = reasoning is not None and reasoning.enabled
    if thinking_active and (
        dialect in {DialectKind.OPENAI_REASONING, DialectKind.DEEPSEEK}
        or protocol in {ProtocolKind.ANTHROPIC_MESSAGES, ProtocolKind.OPENAI_RESPONSES}
    ):
        temperature = None
        top_p = None

    # 仅 OpenAI Responses API 原生识别有状态 previous_response_id，跨协议降级时必须剥离
    prev_resp_id = (
        request.previous_response_id if protocol == ProtocolKind.OPENAI_RESPONSES else None
    )

    messages = list(request.messages)
    resp_fmt = request.response_format
    if (
        resp_fmt.kind == "json_schema"
        and resp_fmt.json_schema is not None
        and ModelCapability.JSON_SCHEMA not in capabilities
    ):
        # 结构化输出优雅降级：注入 Schema 说明到系统提示词
        schema_str = json.dumps(resp_fmt.json_schema, ensure_ascii=False)
        instruction = (
            "\n\n[输出格式硬性约束] 请严格只输出符合以下 JSON Schema 的合法 JSON，"
            "不要附加任何解释或代码块标记：\n"
            f"{schema_str}"
        )
        if messages and messages[0].role == "system":
            first = messages[0]
            messages[0] = CanonicalMessage(
                role="system",
                parts=(*first.parts, TextPart(instruction)),
            )
        else:
            messages.insert(0, CanonicalMessage.system(instruction.strip()))

        fallback_kind: Literal["text", "json_object"] = (
            "json_object" if ModelCapability.JSON_OBJECT in capabilities else "text"
        )
        resp_fmt = ResponseFormatConfig(kind=fallback_kind)

    return dataclasses.replace(
        request,
        messages=tuple(messages),
        temperature=temperature,
        top_p=top_p,
        max_output_tokens=max_tokens,
        reasoning=reasoning,
        response_format=resp_fmt,
        previous_response_id=prev_resp_id,
    )


def extract_clean_json_text(raw_text: str) -> str:
    """从降级模型输出中剥离可能包裹的 ```json 围栏，返回干净 JSON 字符串。"""
    stripped = raw_text.strip()
    match = _FENCED_JSON_RE.search(stripped)
    if match:
        return match.group(1).strip()
    return stripped
