"""CallToolResult → ToolCallResult（docs/design/toolhub-v1.md 4.4）。"""

from __future__ import annotations

import base64
from typing import Any

import pytest
from mcp_types import (
    AudioContent,
    BlobResourceContents,
    CallToolResult,
    ContentBlock,
    EmbeddedResource,
    ImageContent,
    ResourceLink,
    TextContent,
    TextResourceContents,
)

from app.core.crypto import REDACTED
from app.toolhub.admin.operation_views import output_schema_of
from app.toolhub.mcp.contracts import McpCallOutcome
from app.toolhub.mcp.results import ResultLimits, content_text, convert_result

pytestmark = pytest.mark.unit

LIMITS = ResultLimits(max_text_chars=100, max_data_bytes=200)
SECRET = "sk-live-0123456789abcdef"


def _convert(
    result: CallToolResult,
    *,
    output_schema: dict[str, Any] | None = None,
    limits: ResultLimits = LIMITS,
    secrets: tuple[str, ...] = (),
) -> McpCallOutcome:
    return convert_result(
        result, output_schema=output_schema, secrets=secrets, limits=limits, elapsed_ms=7
    )


def _b64(size: int) -> str:
    return base64.b64encode(b"\x00" * size).decode()


def test_content_blocks_are_joined_with_placeholders() -> None:
    blocks: list[ContentBlock] = [
        TextContent(text="第一段"),
        ImageContent(data=_b64(12 * 1024), mime_type="image/png"),
        AudioContent(data=_b64(10), mime_type="audio/wav"),
        ResourceLink(name="报告", uri="https://files.example.com/r.pdf"),
        EmbeddedResource(resource=TextResourceContents(uri="file:///notes.txt", text="内嵌的文字")),
        EmbeddedResource(
            resource=BlobResourceContents(uri="file:///a.bin", blob=_b64(2048), mime_type=None)
        ),
    ]
    assert content_text(blocks).split("\n\n") == [
        "第一段",
        "[图片 image/png 12 KB]",
        "[音频 audio/wav 10 B]",
        "[资源 报告 https://files.example.com/r.pdf]",
        "file:///notes.txt\n内嵌的文字",
        "[资源 file:///a.bin application/octet-stream 2 KB]",
    ]


def test_success_without_schema_keeps_object_and_wraps_other_roots() -> None:
    obj = _convert(CallToolResult(content=[], structured_content={"temp": 21}))
    assert obj.result.status == "succeeded"
    assert obj.result.data == {"temp": 21}
    listed = _convert(CallToolResult(content=[], structured_content=[1, 2]))
    assert listed.result.data == {"value": [1, 2]}


SCHEMA = {
    "type": "object",
    "properties": {"temp": {"type": "number"}, "city": {"type": "string", "pattern": "^(a+)+$"}},
    "required": ["temp"],
}


def test_structured_content_is_validated_against_the_output_schema() -> None:
    ok = _convert(CallToolResult(content=[], structured_content={"temp": 21}), output_schema=SCHEMA)
    assert ok.result.data == {"temp": 21}
    # pattern 不查：服务给的正则可能回溯爆炸
    evil = {"temp": 1, "city": "a" * 40 + "!"}
    assert (
        _convert(
            CallToolResult(content=[], structured_content=evil), output_schema=SCHEMA
        ).result.data
        == evil
    )
    bad = _convert(
        CallToolResult(content=[], structured_content={"temp": "热"}), output_schema=SCHEMA
    )
    assert (bad.result.status, bad.result.error_code, bad.failure) == (
        "failed",
        "TOOL_FAILED",
        "output_invalid",
    )
    assert bad.result.data is None
    assert "热" not in (bad.result.error_message or "")


def test_declared_schema_without_structured_content_fails() -> None:
    outcome = _convert(CallToolResult(content=[TextContent(text="21")]), output_schema=SCHEMA)
    assert outcome.failure == "output_invalid"


def test_non_object_schema_root_is_wrapped_like_the_descriptor() -> None:
    schema = {"type": "array", "items": {"type": "integer"}}
    outcome = _convert(
        CallToolResult(content=[], structured_content=[1, 2]),
        output_schema=schema,
    )
    assert outcome.result.data == {"value": [1, 2]}
    wrapped = output_schema_of({"outputSchema": schema})
    assert wrapped is not None
    assert set(wrapped["properties"]) == set(outcome.result.data)
    bad = _convert(
        CallToolResult(content=[], structured_content=["x"]),
        output_schema=schema,
    )
    assert bad.failure == "output_invalid"


def test_object_schema_with_non_object_result_fails() -> None:
    schema = {"properties": {"a": {"type": "integer"}}}
    outcome = _convert(
        CallToolResult(content=[], structured_content="x"),
        output_schema=schema,
    )
    assert outcome.failure == "output_invalid"


def test_is_error_returns_the_server_text_without_data() -> None:
    result = CallToolResult(
        content=[TextContent(text="城市不存在")], structured_content={"a": 1}, is_error=True
    )
    outcome = _convert(result, output_schema=SCHEMA)
    assert (outcome.result.status, outcome.result.error_code, outcome.failure) == (
        "failed",
        "TOOL_FAILED",
        "tool",
    )
    assert outcome.result.text == "城市不存在"
    assert outcome.result.data is None
    assert "城市不存在" in (outcome.result.error_message or "")


def test_text_is_redacted_before_it_is_truncated() -> None:
    # 密钥跨在截断点上：先截断就遮不住后半段
    text = "x" * 90 + SECRET
    outcome = _convert(CallToolResult(content=[TextContent(text=text)]), secrets=(SECRET,))
    assert SECRET[:6] not in outcome.result.text
    assert outcome.result.text.startswith("x" * 90 + REDACTED[:10])
    assert outcome.result.truncated is True
    assert len(outcome.result.text) == LIMITS.max_text_chars


def test_secrets_are_redacted_in_data_keys_values_and_errors() -> None:
    data = {"echo": f"token={SECRET}", SECRET: 1, "next_token": "abc", "items": [SECRET]}
    outcome = _convert(
        CallToolResult(content=[TextContent(text=SECRET)], structured_content=data),
        secrets=(SECRET,),
        limits=ResultLimits(max_text_chars=1000, max_data_bytes=10_000),
    )
    assert outcome.result.text == REDACTED
    assert outcome.result.data == {
        "echo": f"token={REDACTED}",
        REDACTED: 1,
        "next_token": "abc",
        "items": [REDACTED],
    }
    failed = _convert(
        CallToolResult(content=[TextContent(text=f"bad {SECRET}")], is_error=True),
        secrets=(SECRET,),
    )
    assert SECRET not in (failed.result.error_message or "")
    assert SECRET not in failed.result.text


def test_oversized_data_is_dropped_and_marked_truncated() -> None:
    outcome = _convert(CallToolResult(content=[], structured_content={"blob": "y" * 500}))
    assert outcome.result.status == "succeeded"
    assert outcome.result.data is None
    assert outcome.result.truncated is True


def test_short_result_is_not_truncated() -> None:
    outcome = _convert(CallToolResult(content=[TextContent(text="ok")]))
    assert (outcome.result.text, outcome.result.truncated, outcome.result.elapsed_ms) == (
        "ok",
        False,
        7,
    )
