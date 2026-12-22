"""副作用的初始值（docs/design/toolhub-v1.md 3.3、3.6）。"""

from __future__ import annotations

import pytest
from mcp_types import Tool, ToolAnnotations

from app.core.utils import utcnow
from app.toolhub.admin.sync import OperationChoice, new_operation_row
from app.toolhub.enums import ReviewStatus, SideEffectSource
from app.toolhub.mcp.discovery import (
    FetchedTools,
    NormalizedOperation,
    initial_side_effect,
    normalize_tools,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("annotations", "expected"),
    [
        (ToolAnnotations(read_only_hint=True), False),
        (ToolAnnotations(read_only_hint=False), True),
        (ToolAnnotations(destructive_hint=False, idempotent_hint=True), True),
        (ToolAnnotations(), True),
        (None, True),
    ],
)
def test_side_effect_is_not_read_only_hint(
    annotations: ToolAnnotations | None, *, expected: bool
) -> None:
    assert initial_side_effect(annotations) is expected


def _operation(read_only: bool | None) -> NormalizedOperation:
    annotations = None if read_only is None else ToolAnnotations(read_only_hint=read_only)
    tool = Tool(name="op", input_schema={"type": "object"}, annotations=annotations)
    return normalize_tools(FetchedTools((tool,), truncated=False, ttl_ms=None)).operations[0]


def test_new_operation_from_sync_is_pending_enabled_with_annotation_default() -> None:
    row = new_operation_row("tool_1", _operation(read_only=True), now=utcnow())
    assert row.review_status == ReviewStatus.PENDING
    assert row.enabled is True
    assert row.side_effect is False
    assert row.side_effect_source == SideEffectSource.ANNOTATION
    assert row.approved_hash is None


def test_registration_choice_with_matching_hash_is_approved_by_registrant() -> None:
    operation = _operation(read_only=True)
    choice = OperationChoice(operation.definition_hash, enabled=False, side_effect=True)
    row = new_operation_row("tool_1", operation, now=utcnow(), choice=choice, approved_by="usr_a")
    assert row.review_status == ReviewStatus.APPROVED
    assert row.approved_hash == operation.definition_hash
    assert row.approved_definition == operation.definition
    assert row.approved_by == "usr_a"
    assert (row.enabled, row.side_effect) == (False, True)
    assert row.side_effect_source == SideEffectSource.ADMIN


def test_registration_choice_with_stale_hash_stays_pending() -> None:
    operation = _operation(read_only=None)
    choice = OperationChoice("0" * 64, enabled=False, side_effect=False)
    row = new_operation_row("tool_1", operation, now=utcnow(), choice=choice, approved_by="usr_a")
    assert row.review_status == ReviewStatus.PENDING
    assert row.approved_by is None
    assert row.enabled is False
    # 定义变了，管理员的「没有副作用」不沿用，按 annotations 缺省的「有」
    assert row.side_effect is True
