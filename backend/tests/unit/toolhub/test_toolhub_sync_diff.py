"""同步的比对与定义的校验（docs/design/toolhub-v1.md 3.4）。"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from mcp_types import Tool

from app.core.config import Settings
from app.core.utils import utcnow
from app.toolhub.admin.sync import (
    SyncChanges,
    apply_failure,
    changed_payload,
    diff_operations,
    new_operation_row,
    next_interval_seconds,
)
from app.toolhub.enums import DefinitionSkipReason, ReviewStatus, SyncStatus, WarningCode
from app.toolhub.mcp.discovery import (
    DESCRIPTION_MAX_CHARS,
    SCHEMA_MAX_BYTES,
    SCHEMA_MAX_DEPTH,
    FetchedTools,
    ToolListing,
    normalize_tools,
)
from app.toolhub.tables import OPERATIONS_PER_TOOL_MAX, InstalledToolTable, ToolOperationTable

pytestmark = pytest.mark.unit

TOOL_ID = "tool_sync"
OBJECT = {"type": "object"}


def _tool(name: str, description: str = "说明", **fields: Any) -> Tool:
    return Tool.model_validate(
        {"name": name, "description": description, "input_schema": OBJECT, **fields}
    )


def _listing(*tools: Tool, truncated: bool = False) -> ToolListing:
    return normalize_tools(FetchedTools(tools, truncated=truncated, ttl_ms=None))


def _approved(tool: Tool) -> ToolOperationTable:
    """库里一行复核通过的操作。"""
    (operation,) = _listing(tool).operations
    row = new_operation_row(TOOL_ID, operation, now=utcnow())
    row.approved_definition = row.current_definition
    row.approved_hash = row.current_hash
    row.approved_at = utcnow()
    row.review_status = ReviewStatus.APPROVED.value
    return row


def test_new_operations_are_inserted_pending_and_enabled() -> None:
    new_rows, changes = diff_operations(TOOL_ID, [], _listing(_tool("a"), _tool("b")), now=utcnow())
    assert [row.name for row in new_rows] == ["a", "b"]
    assert [row.position for row in new_rows] == [0, 1]
    assert all(row.review_status == ReviewStatus.PENDING and row.enabled for row in new_rows)
    assert changes == SyncChanges(added=("a", "b"))


def test_unchanged_hash_keeps_approved_and_reports_nothing() -> None:
    row = _approved(_tool("a"))
    before = row.last_seen_at
    new_rows, changes = diff_operations(TOOL_ID, [row], _listing(_tool("a")), now=utcnow())
    assert new_rows == []
    assert not changes.any
    assert row.review_status == ReviewStatus.APPROVED
    assert row.last_seen_at >= before


def test_changed_definition_becomes_changed_and_keeps_the_approved_copy() -> None:
    row = _approved(_tool("a"))
    approved_hash = row.approved_hash
    _, changes = diff_operations(TOOL_ID, [row], _listing(_tool("a", "新的说明")), now=utcnow())
    assert changes == SyncChanges(changed=("a",))
    assert row.review_status == ReviewStatus.CHANGED
    assert row.approved_hash == approved_hash
    assert row.current_hash != approved_hash
    assert row.current_definition["description"] == "新的说明"


def test_reverting_to_the_approved_definition_restores_approved() -> None:
    row = _approved(_tool("a"))
    diff_operations(TOOL_ID, [row], _listing(_tool("a", "改过")), now=utcnow())
    _, changes = diff_operations(TOOL_ID, [row], _listing(_tool("a")), now=utcnow())
    assert changes == SyncChanges(changed=("a",))
    assert row.review_status == ReviewStatus.APPROVED


def test_missing_operation_is_removed_and_comes_back_as_added() -> None:
    row = _approved(_tool("a"))
    kept = _approved(_tool("b"))
    _, gone = diff_operations(TOOL_ID, [row, kept], _listing(_tool("b")), now=utcnow())
    assert gone == SyncChanges(removed=("a",))
    assert row.review_status == ReviewStatus.REMOVED
    # 再同步一次，已移除的不再重复报
    _, again = diff_operations(TOOL_ID, [row, kept], _listing(_tool("b")), now=utcnow())
    assert not again.any
    _, back = diff_operations(TOOL_ID, [row, kept], _listing(_tool("a"), _tool("b")), now=utcnow())
    assert back == SyncChanges(added=("a",))
    assert row.review_status == ReviewStatus.APPROVED


def test_never_reviewed_operation_stays_pending_when_it_changes() -> None:
    (operation,) = _listing(_tool("a")).operations
    row = new_operation_row(TOOL_ID, operation, now=utcnow())
    _, changes = diff_operations(TOOL_ID, [row], _listing(_tool("a", "又改了")), now=utcnow())
    assert changes == SyncChanges(changed=("a",))
    assert row.review_status == ReviewStatus.PENDING


def test_changed_payload_lists_changed_operations_with_status() -> None:
    row = _approved(_tool("a"))
    new_rows, changes = diff_operations(
        TOOL_ID, [row], _listing(_tool("a", "x"), _tool("b")), now=utcnow()
    )
    payload = changed_payload(TOOL_ID, [row, *new_rows], changes)
    assert payload == {
        "tool_id": TOOL_ID,
        "operations": [
            {"name": "a", "review_status": "changed"},
            {"name": "b", "review_status": "pending"},
        ],
    }


# ---------------------------------------------------------------- 校验与上限


def _skipped(listing: ToolListing) -> dict[str, str]:
    return {
        str(item["params"]["operation"]): str(item["params"]["reason"])
        for item in listing.warnings
        if item["code"] == WarningCode.DEFINITION_SKIPPED
    }


def _deep_schema(depth: int) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string"}
    for _ in range(depth):
        schema = {"type": "object", "properties": {"x": schema}}
    return schema


def test_invalid_definitions_are_skipped_with_a_warning() -> None:
    header_schema = {
        "type": "object",
        "properties": {"region": {"type": "string", "x-mcp-header": "bad header"}},
    }
    big = {"type": "object", "description": "x" * (SCHEMA_MAX_BYTES + 1)}
    listing = _listing(
        _tool("ok"),
        _tool("bad name"),
        _tool(".."),
        _tool("ok"),
        _tool("array_root", input_schema={"type": "array"}),
        _tool("too_big", input_schema=big),
        _tool("too_deep", input_schema=_deep_schema(SCHEMA_MAX_DEPTH)),
        _tool("deep_output", output_schema=_deep_schema(SCHEMA_MAX_DEPTH)),
        _tool("bad_header", input_schema=header_schema),
    )
    assert [operation.name for operation in listing.operations] == ["ok"]
    assert _skipped(listing) == {
        "bad name": DefinitionSkipReason.INVALID_NAME,
        "..": DefinitionSkipReason.INVALID_NAME,
        "ok": DefinitionSkipReason.INVALID_NAME,
        "array_root": DefinitionSkipReason.INPUT_SCHEMA_NOT_OBJECT,
        "too_big": DefinitionSkipReason.SCHEMA_TOO_LARGE,
        "too_deep": DefinitionSkipReason.SCHEMA_TOO_DEEP,
        "deep_output": DefinitionSkipReason.SCHEMA_TOO_DEEP,
        "bad_header": DefinitionSkipReason.INVALID_MCP_HEADER,
    }


def test_more_than_200_operations_are_cut_with_a_warning() -> None:
    tools = tuple(_tool(f"op_{index}") for index in range(OPERATIONS_PER_TOOL_MAX))
    listing = _listing(*tools, truncated=True)
    assert len(listing.operations) == OPERATIONS_PER_TOOL_MAX
    codes = [item["code"] for item in listing.warnings]
    assert codes == [WarningCode.TOO_MANY_OPERATIONS]
    assert listing.warnings[0]["params"] == {"limit": OPERATIONS_PER_TOOL_MAX}


def test_long_description_is_truncated_with_an_operation_warning() -> None:
    (operation,) = _listing(_tool("a", "长" * (DESCRIPTION_MAX_CHARS + 5))).operations
    assert len(operation.definition["description"]) == DESCRIPTION_MAX_CHARS
    assert {"code": "description_truncated", "params": {"length": DESCRIPTION_MAX_CHARS + 5}} in (
        operation.warnings
    )


# ---------------------------------------------------------------- 间隔


def _settings(test_settings: Settings) -> Settings:
    return test_settings.model_copy(update={"toolhub_sync_jitter_ratio": 0.0})


def test_interval_uses_ttl_clamped_to_bounds(test_settings: Settings) -> None:
    settings = _settings(test_settings)
    low = settings.toolhub_sync_min_interval_seconds
    high = settings.toolhub_sync_max_interval_seconds
    default = settings.toolhub_sync_default_interval_seconds
    assert next_interval_seconds(settings, ttl_ms=None, failures=0) == default
    assert next_interval_seconds(settings, ttl_ms=1, failures=0) == low
    assert next_interval_seconds(settings, ttl_ms=10**12, failures=0) == high
    mid = (low + 60) * 1000
    assert next_interval_seconds(settings, ttl_ms=mid, failures=0) == low + 60


def test_failures_double_the_interval_up_to_the_maximum(test_settings: Settings) -> None:
    settings = _settings(test_settings)
    default = settings.toolhub_sync_default_interval_seconds
    assert next_interval_seconds(settings, ttl_ms=None, failures=1) == default * 2
    assert next_interval_seconds(settings, ttl_ms=None, failures=2) == default * 4
    high = settings.toolhub_sync_max_interval_seconds
    assert next_interval_seconds(settings, ttl_ms=None, failures=30) == high


def test_jitter_stays_within_the_ratio(test_settings: Settings) -> None:
    ratio = test_settings.toolhub_sync_jitter_ratio
    default = test_settings.toolhub_sync_default_interval_seconds
    values = [next_interval_seconds(test_settings, ttl_ms=None, failures=0) for _ in range(50)]
    assert all(default * (1 - ratio) <= value <= default * (1 + ratio) for value in values)


def test_failure_keeps_operations_and_backs_off(test_settings: Settings) -> None:
    settings = _settings(test_settings)
    now = utcnow()
    tool = InstalledToolTable(sync_failures=0, sync_status=SyncStatus.OK.value)
    apply_failure(tool, "连不上服务" * 200, now=now, settings=settings)
    assert tool.sync_status == SyncStatus.FAILED
    assert tool.sync_failures == 1
    assert tool.last_sync_error is not None
    assert len(tool.last_sync_error) <= 512
    expected = now + timedelta(seconds=settings.toolhub_sync_default_interval_seconds * 2)
    assert tool.next_sync_at == expected
