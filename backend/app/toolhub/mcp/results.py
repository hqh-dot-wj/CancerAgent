"""CallToolResult → ToolCallResult（docs/design/toolhub-v1.md 4.4）。

- content 拼成 text：text 原样，多段之间空一行；图片、音频换成占位（[图片 image/png 12 KB]）；
  resource_link 换成 [资源 名称 URI]，不去取；内嵌资源有 text 的取 text、前面加一行 URI，
  只有 blob 的换成占位；
- structuredContent 放进 data：给了 outputSchema 先按它校验（execution/schemas.py 的校验器，
  不跑正则），不合法、或声明了却没给，都按 output_invalid 失败；
- 包装和 OperationDescriptor.output_schema 的一层一致（admin/operation_views.py 的
  output_schema_of）：声明的 schema 根是对象时 data 就是结构化结果（这时结果的根不是对象也按
  output_invalid）；根不是对象时包成 {"value": …}。没声明（或是空的 {}）的，按结果本身：根是对象的
  原样，其余包一层；
  isError 的结果不校验、不给 data；
- 先脱敏再截断（截断可能把密钥切成两半，先截就遮不住了）：这次用到的密钥在 text、data（键和值）、
  错误说明里都换成 ***REDACTED***。data 不用 core 的 redact_value：它按键名把含 token、secret 的
  字段整个遮掉，工具结果里的 next_token、input_tokens 会被误伤；
- text 超过 TOOLHUB_RESULT_MAX_TEXT_CHARS 截断，data 序列化后超过 TOOLHUB_RESULT_MAX_DATA_BYTES
  丢掉，都标 truncated。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mcp_types import (
    AudioContent,
    BlobResourceContents,
    CallToolResult,
    ContentBlock,
    EmbeddedResource,
    ImageContent,
    ResourceLink,
    TextContent,
)

from app.core.config import Settings
from app.core.crypto import redact_text
from app.toolhub.enums import CallErrorCode
from app.toolhub.execution.schemas import (
    WRAPPED_VALUE_KEY,
    is_object_schema,
    issues_text,
    schema_issues,
)
from app.toolhub.mcp.contracts import McpCallOutcome, McpFailure
from app.toolhub.mcp.discovery import canonical_json
from app.toolhub.mcp.errors import CallFailure
from app.toolhub.service import ToolCallResult
from app.toolhub.tables import ERROR_MAX_LENGTH

__all__ = [
    "ResultLimits",
    "content_text",
    "convert_result",
    "failure_outcome",
    "ordered_secrets",
    "redact_data",
    "wrap_structured",
]

_KIB = 1024
_MIB = 1024 * 1024
# base64 每 4 个字符是 3 个字节
_B64_CHARS = 4
_B64_BYTES = 3
_BLOCK_SEPARATOR = "\n\n"
_ELLIPSIS = "…"


@dataclass(frozen=True, slots=True)
class ResultLimits:
    max_text_chars: int
    max_data_bytes: int

    @classmethod
    def from_settings(cls, settings: Settings) -> ResultLimits:
        return cls(settings.toolhub_result_max_text_chars, settings.toolhub_result_max_data_bytes)


def _size(num_bytes: int) -> str:
    if num_bytes < _KIB:
        return f"{num_bytes} B"
    if num_bytes < _MIB:
        return f"{math.ceil(num_bytes / _KIB)} KB"
    return f"{num_bytes / _MIB:.1f} MB"


def _decoded_size(data: str) -> int:
    stripped = data.strip()
    padding = len(stripped) - len(stripped.rstrip("="))
    return max(len(stripped) * _B64_BYTES // _B64_CHARS - padding, 0)


def _embedded(block: EmbeddedResource) -> str:
    resource = block.resource
    if isinstance(resource, BlobResourceContents):
        mime = resource.mime_type or "application/octet-stream"
        return f"[资源 {resource.uri} {mime} {_size(_decoded_size(resource.blob))}]"
    return f"{resource.uri}\n{resource.text}"


def _block_text(block: ContentBlock) -> str:
    if isinstance(block, TextContent):
        return block.text
    if isinstance(block, ImageContent):
        return f"[图片 {block.mime_type} {_size(_decoded_size(block.data))}]"
    if isinstance(block, AudioContent):
        return f"[音频 {block.mime_type} {_size(_decoded_size(block.data))}]"
    if isinstance(block, ResourceLink):
        return f"[资源 {block.name} {block.uri}]"
    return _embedded(block)


def content_text(blocks: Sequence[ContentBlock]) -> str:
    return _BLOCK_SEPARATOR.join(_block_text(block) for block in blocks)


def wrap_structured(value: Any) -> dict[str, Any]:
    """没声明 outputSchema 时：根是对象的原样，其余（数组、字符串、数字……）包成 {"value": …}。"""
    return dict(value) if isinstance(value, Mapping) else {WRAPPED_VALUE_KEY: value}


def redact_data(value: Any, secrets: Sequence[str]) -> Any:
    """字符串里出现的密钥换成 ***REDACTED***，键也一样；其余原样。"""
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, Mapping):
        return {redact_text(str(k), secrets): redact_data(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_data(item, secrets) for item in value]
    return value


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + _ELLIPSIS


def ordered_secrets(secrets: Sequence[str]) -> tuple[str, ...]:
    """长的在前：地址里含着令牌时，先替换整条地址，再替换令牌。"""
    return tuple(sorted(set(secrets), key=len, reverse=True))


def failure_outcome(
    failure: CallFailure, *, secrets: Sequence[str], elapsed_ms: int, text: str = ""
) -> McpCallOutcome:
    """失败的结果：说明和 text 都先脱敏；说明截到 512 个字符（last_call_error 的列宽）。"""
    secrets = ordered_secrets(secrets)
    result = ToolCallResult(
        status=failure.status,
        text=redact_text(text, secrets),
        data=None,
        error_code=failure.error_code,
        error_message=_clip(redact_text(failure.message, secrets), ERROR_MAX_LENGTH),
        elapsed_ms=elapsed_ms,
        truncated=False,
    )
    return McpCallOutcome(result=result, failure=failure.failure, resync=failure.resync)


def _tool_failed(failure: McpFailure, message: str) -> CallFailure:
    return CallFailure("failed", CallErrorCode.TOOL_FAILED.value, failure, message)


def _structured(
    result: CallToolResult, output_schema: Mapping[str, Any] | None
) -> tuple[dict[str, Any] | None, str | None]:
    """返回 (data, 问题)；问题不为空时按 output_invalid 失败。"""
    structured = result.structured_content
    if not output_schema:
        # 空的 {} 和没声明一样：OperationDescriptor 那边也不给 output_schema
        return (None if structured is None else wrap_structured(structured)), None
    if structured is None:
        return None, "操作声明了 outputSchema，结果里却没有 structuredContent"
    issues = schema_issues(output_schema, structured)
    if issues:
        return None, f"结构化结果不符合 outputSchema：{issues_text(issues)}"
    if not is_object_schema(output_schema):
        return {WRAPPED_VALUE_KEY: structured}, None
    if not isinstance(structured, Mapping):
        return None, "结构化结果不符合 outputSchema：根不是对象"
    return dict(structured), None


def _limited(
    text: str, data: dict[str, Any] | None, limits: ResultLimits
) -> tuple[str, dict[str, Any] | None, bool]:
    truncated = False
    if len(text) > limits.max_text_chars:
        text, truncated = text[: limits.max_text_chars], True
    if data is not None and len(canonical_json(data).encode("utf-8")) > limits.max_data_bytes:
        data, truncated = None, True
    return text, data, truncated


def convert_result(
    result: CallToolResult,
    *,
    output_schema: Mapping[str, Any] | None,
    secrets: Sequence[str],
    limits: ResultLimits,
    elapsed_ms: int,
) -> McpCallOutcome:
    """output_schema 是复核过的、没包装的 outputSchema。"""
    secrets = ordered_secrets(secrets)
    text = redact_text(content_text(result.content), secrets)
    if result.is_error:
        # 服务给的错误说明原样交回模型自行纠正（4.5），按文本上限截断
        text = text[: limits.max_text_chars]
        failure = _tool_failed("tool", f"工具返回了错误：{text}")
        return failure_outcome(failure, secrets=secrets, elapsed_ms=elapsed_ms, text=text)
    data, problem = _structured(result, output_schema)
    if problem is not None:
        failure = _tool_failed("output_invalid", problem)
        return failure_outcome(failure, secrets=secrets, elapsed_ms=elapsed_ms)
    try:
        redacted = redact_data(data, secrets) if secrets else data
    except RecursionError:
        failure = _tool_failed("output_invalid", "结构化结果嵌套太深")
        return failure_outcome(failure, secrets=secrets, elapsed_ms=elapsed_ms)
    text, data, truncated = _limited(text, redacted, limits)
    converted = ToolCallResult(
        status="succeeded",
        text=text,
        data=data,
        error_code=None,
        error_message=None,
        elapsed_ms=elapsed_ms,
        truncated=truncated,
    )
    return McpCallOutcome(result=converted)
