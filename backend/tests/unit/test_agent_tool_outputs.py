"""工具节点的输出字段：docs/api/dsl-fixtures/tool-output-fields.json 的共用样例，加两条上限。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.agent.dsl.nodes.tool import OPERATION_NAME_MAX_LENGTH, TOOL_OUTPUT_FIELDS_MAX
from app.agent.dsl.tool_outputs import output_fields_of, output_name

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).resolve().parents[3] / "docs" / "api" / "dsl-fixtures"
CASES: list[dict[str, Any]] = json.loads(
    (FIXTURE / "tool-output-fields.json").read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_output_fields_match_the_shared_fixture(case: dict[str, Any]) -> None:
    fields = output_fields_of(case["output_schema"])
    assert [item.model_dump(mode="json") for item in fields] == case["fields"]


def test_output_fields_stop_at_the_limit() -> None:
    properties = {f"f{index}": {"type": "string"} for index in range(TOOL_OUTPUT_FIELDS_MAX + 6)}
    fields = output_fields_of({"type": "object", "properties": properties})
    assert len(fields) == TOOL_OUTPUT_FIELDS_MAX
    assert fields[-1].name == f"f{TOOL_OUTPUT_FIELDS_MAX - 1}"


def test_keys_longer_than_an_operation_name_are_skipped() -> None:
    key = "a" * (OPERATION_NAME_MAX_LENGTH + 1)
    assert output_name(key) is None
    assert output_fields_of({"type": "object", "properties": {key: {"type": "string"}}}) == ()
