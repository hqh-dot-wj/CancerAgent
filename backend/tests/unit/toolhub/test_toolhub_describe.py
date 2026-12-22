"""describe_bindings、check_bindings（docs/design/toolhub-v1.md 8.2、8.3）。

- 描述：只列可调用的操作，顺序同画布（工具里的 position）；字段取自已复核的定义，和绑定接口用
  同一套函数；tool_name 是工具的显示名；别的智能体的绑定不出现；
- 问题：8.3 表里的每一行，以及命中第一条就停、refs 去重、发布人的授权只查一次；
- 能不能调用和绑定接口（admin/binding_rules.py）的判断一致。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.core.config import Settings
from app.iam.permissions import Level
from app.iam.principal import Principal
from app.toolhub.admin.binding_rules import binding_issue, operation_issue
from app.toolhub.admin.operation_views import display_title, input_schema_of, output_schema_of
from app.toolhub.enums import CredentialMode, ReviewStatus, ToolStatus
from app.toolhub.execution.availability import is_callable
from app.toolhub.execution.bindings_view import DESCRIPTION_MAX_CHARS
from app.toolhub.execution.rows import BoundOperation, BoundTool
from tests.helpers.toolhub_execution_fakes import (
    AGENT_A,
    AGENT_B,
    PUBLISHER,
    Harness,
    World,
    build_harness,
)

pytestmark = pytest.mark.unit

OBJECT_OUTPUT = {"type": "object", "properties": {"id": {"type": "string"}}}


@pytest.fixture
def harness(test_settings: Settings) -> Harness:
    return build_harness(test_settings)


# ---------------------------------------------------------------- describe_bindings


async def test_describe_lists_callable_operations_in_tool_order(harness: Harness) -> None:
    world = harness.world
    tool = world.add_tool(name="CRM 工具")
    world.add_operation(tool, "search", position=2, title="搜索", description="按名字搜索")
    world.add_operation(tool, "create", position=0, side_effect=True, output_schema=OBJECT_OUTPUT)
    world.add_operation(tool, "pending", position=1, status=ReviewStatus.PENDING)
    world.add_operation(tool, "off", position=3, enabled=False)
    binding = world.add_binding(
        tool, operations=["search", "create", "pending", "off", "gone"], require_confirmation=False
    )

    found = await harness.service.describe_bindings(str(AGENT_A), [binding.id])

    items = found[binding.id]
    assert [item.operation for item in items] == ["create", "search"]
    create, search = items
    assert create.tool_name == "CRM 工具"
    assert search.tool_name == "CRM 工具"
    assert create.function_name == f"{binding.alias}_create"
    assert create.side_effect is True
    assert create.requires_confirmation is True
    assert create.output_schema == OBJECT_OUTPUT
    assert search.title == "搜索"
    assert search.description == "按名字搜索"
    assert search.requires_confirmation is False
    assert search.timeout_ms == tool.timeout_ms
    assert search.input_schema == {"type": "object", "properties": {}}
    assert harness.sessions.log.count("readonly") == 1


async def test_describe_fields_match_binding_api_helpers(harness: Harness) -> None:
    world = harness.world
    tool = world.add_tool()
    scalar_output = {"type": "string"}
    row = world.add_operation(tool, "echo", output_schema=scalar_output, title=None)
    binding = world.add_binding(tool, operations=["echo"], require_confirmation=True)

    (item,) = (await harness.service.describe_bindings(str(AGENT_A), [binding.id]))[binding.id]

    approved = row.approved_definition
    assert approved is not None
    assert item.title == display_title(approved, "echo")
    assert item.input_schema == input_schema_of(approved)
    assert item.output_schema == output_schema_of(approved)
    assert item.output_schema is not None and "value" in item.output_schema["properties"]
    assert item.requires_confirmation is True


async def test_describe_uses_approved_definition_not_current(harness: Harness) -> None:
    world = harness.world
    tool = world.add_tool()
    world.add_operation(tool, "search", description="新的描述，管理员还没看过")
    row = world.operations[-1]
    row.approved_definition = {
        "name": "search",
        "description": "复核过的描述",
        "inputSchema": {"type": "object"},
    }
    binding = world.add_binding(tool, operations=["search"])

    (item,) = (await harness.service.describe_bindings(str(AGENT_A), [binding.id]))[binding.id]

    assert item.description == "复核过的描述"


async def test_describe_truncates_description(harness: Harness) -> None:
    world = harness.world
    tool = world.add_tool()
    world.add_operation(tool, "long", description="长" * (DESCRIPTION_MAX_CHARS + 100))
    binding = world.add_binding(tool, operations=["long"])

    (item,) = (await harness.service.describe_bindings(str(AGENT_A), [binding.id]))[binding.id]

    assert len(item.description) == DESCRIPTION_MAX_CHARS


@pytest.mark.parametrize(
    "change",
    [
        {"tool": {"status": ToolStatus.DISABLED.value}},
        {"tool": {"status": ToolStatus.REVOKED.value}},
        {"tool": {"credential_mode": CredentialMode.PER_BINDING.value}},
    ],
)
async def test_describe_gives_empty_tuple_when_nothing_callable(
    harness: Harness, change: dict[str, dict[str, Any]]
) -> None:
    world = harness.world
    tool = world.add_tool(**change["tool"])
    world.add_operation(tool, "search")
    binding = world.add_binding(tool, operations=["search"])

    found = await harness.service.describe_bindings(str(AGENT_A), [binding.id])

    assert found == {binding.id: ()}


async def test_describe_skips_other_agents_and_unknown_ids(harness: Harness) -> None:
    world = harness.world
    tool = world.add_tool()
    world.add_operation(tool, "search")
    mine = world.add_binding(tool, operations=["search"])
    theirs = world.add_binding(tool, agent_id=AGENT_B, operations=["search"])

    found = await harness.service.describe_bindings(
        str(AGENT_A), [mine.id, theirs.id, "bnd_missing", mine.id]
    )

    assert set(found) == {mine.id}


async def test_describe_with_bad_agent_id_or_no_ids(harness: Harness) -> None:
    assert await harness.service.describe_bindings("not-a-uuid", ["bnd_x"]) == {}
    assert await harness.service.describe_bindings(str(AGENT_A), []) == {}
    assert harness.sessions.log == []


async def test_describe_per_binding_tool_with_binding_secret(harness: Harness) -> None:
    world = harness.world
    tool = world.add_tool(credential_mode=CredentialMode.PER_BINDING.value, secret=None)
    world.add_operation(tool, "search")
    binding = world.add_binding(tool, operations=["search"], secret="binding-token-123456")

    found = await harness.service.describe_bindings(str(AGENT_A), [binding.id])

    assert [item.operation for item in found[binding.id]] == ["search"]


# ---------------------------------------------------------------- check_bindings


def _usable(harness: Harness, *tools: Any) -> None:
    for tool in tools:
        harness.grants.levels[tool.id] = Level.USE


async def _codes(harness: Harness, refs: list[tuple[str, str | None]]) -> list[tuple[str, str]]:
    issues = await harness.service.check_bindings(str(AGENT_A), refs, PUBLISHER)
    return [(issue.binding_id, issue.code) for issue in issues]


async def test_check_passes_for_callable_operation(harness: Harness) -> None:
    world = harness.world
    tool = world.add_tool()
    world.add_operation(tool, "search")
    binding = world.add_binding(tool, operations=["search"])
    _usable(harness, tool)

    assert await _codes(harness, [(binding.id, "search"), (binding.id, None)]) == []


async def test_check_binding_missing_or_other_agent(harness: Harness) -> None:
    world = harness.world
    tool = world.add_tool()
    world.add_operation(tool, "search")
    theirs = world.add_binding(tool, agent_id=AGENT_B, operations=["search"])
    _usable(harness, tool)

    codes = await _codes(harness, [("bnd_missing", None), (theirs.id, "search")])

    assert codes == [
        ("bnd_missing", "TOOL_BINDING_NOT_FOUND"),
        (theirs.id, "TOOL_BINDING_NOT_FOUND"),
    ]


@pytest.mark.parametrize(
    ("status", "code"),
    [(ToolStatus.REVOKED.value, "TOOL_REVOKED"), (ToolStatus.DISABLED.value, "TOOL_DISABLED")],
)
async def test_check_tool_status_comes_before_permission(
    harness: Harness, status: str, code: str
) -> None:
    world = harness.world
    tool = world.add_tool(status=status, credential_mode=CredentialMode.PER_BINDING.value)
    world.add_operation(tool, "search")
    binding = world.add_binding(tool, operations=["search"])

    assert await _codes(harness, [(binding.id, "search")]) == [(binding.id, code)]
    assert harness.grants.calls == 0


async def test_check_permission_comes_before_credential(harness: Harness) -> None:
    world = harness.world
    tool = world.add_tool(credential_mode=CredentialMode.PER_BINDING.value, secret=None)
    world.add_operation(tool, "search", status=ReviewStatus.PENDING)
    binding = world.add_binding(tool, operations=["search"])

    assert await _codes(harness, [(binding.id, "search")]) == [(binding.id, "TOOL_NOT_USABLE")]

    _usable(harness, tool)
    assert await _codes(harness, [(binding.id, "search")]) == [(binding.id, "CREDENTIAL_NOT_FOUND")]


async def test_check_view_level_is_not_enough(harness: Harness) -> None:
    world = harness.world
    tool = world.add_tool()
    world.add_operation(tool, "search")
    binding = world.add_binding(tool, operations=["search"])
    harness.grants.levels[tool.id] = Level.VIEW

    assert await _codes(harness, [(binding.id, "search")]) == [(binding.id, "TOOL_NOT_USABLE")]


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        ("not_in_binding", "TOOL_OPERATION_NOT_FOUND"),
        ("removed", "TOOL_OPERATION_REMOVED"),
        ("missing_row", "TOOL_OPERATION_REMOVED"),
        ("pending", "TOOL_OPERATION_PENDING_REVIEW"),
        ("changed", "TOOL_OPERATION_PENDING_REVIEW"),
        ("disabled", "TOOL_DISABLED"),
    ],
)
async def test_check_operation_rows(harness: Harness, setup: str, code: str) -> None:
    world = harness.world
    tool = world.add_tool()
    statuses = {
        "removed": ReviewStatus.REMOVED,
        "pending": ReviewStatus.PENDING,
        "changed": ReviewStatus.CHANGED,
    }
    if setup != "missing_row":
        world.add_operation(
            tool,
            "op",
            status=statuses.get(setup, ReviewStatus.APPROVED),
            enabled=setup != "disabled",
        )
    binding = world.add_binding(tool, operations=[] if setup == "not_in_binding" else ["op"])
    _usable(harness, tool)

    assert await _codes(harness, [(binding.id, "op")]) == [(binding.id, code)]


async def test_check_whole_binding_needs_one_callable_operation(harness: Harness) -> None:
    world = harness.world
    tool = world.add_tool()
    world.add_operation(tool, "pending", status=ReviewStatus.PENDING)
    world.add_operation(tool, "off", enabled=False)
    world.add_operation(tool, "fine", position=1)
    empty = world.add_binding(tool, operations=["pending", "off"])
    ok = world.add_binding(tool, operations=["pending", "off", "fine"])
    _usable(harness, tool)

    codes = await _codes(harness, [(empty.id, None), (ok.id, None)])

    assert codes == [(empty.id, "TOOL_OPERATION_NOT_FOUND")]


async def test_check_dedupes_refs_and_queries_grants_once(harness: Harness) -> None:
    world = harness.world
    first = world.add_tool()
    second = world.add_tool()
    world.add_operation(first, "a")
    world.add_operation(second, "b")
    one = world.add_binding(first, operations=["a"])
    two = world.add_binding(second, operations=["b"])
    other = world.add_binding(first, operations=["a"])

    refs: list[tuple[str, str | None]] = [
        (one.id, "a"),
        (two.id, "b"),
        (one.id, "a"),
        (other.id, None),
    ]
    codes = await _codes(harness, refs)

    assert codes == [
        (one.id, "TOOL_NOT_USABLE"),
        (two.id, "TOOL_NOT_USABLE"),
        (other.id, "TOOL_NOT_USABLE"),
    ]
    assert harness.grants.calls == 1
    assert harness.sessions.log.count("readonly") == 1


async def test_check_super_admin_has_use(harness: Harness) -> None:
    world = harness.world
    tool = world.add_tool()
    world.add_operation(tool, "search")
    binding = world.add_binding(tool, operations=["search"])
    admin = Principal(
        user_id="usr_root",
        username="root",
        display_name="超管",
        permissions=frozenset(),
        is_super_admin=True,
    )

    issues = await harness.service.check_bindings(str(AGENT_A), [(binding.id, "search")], admin)

    assert issues == []


async def test_check_empty_refs(harness: Harness) -> None:
    assert await harness.service.check_bindings(str(AGENT_A), [], PUBLISHER) == []
    assert harness.sessions.log == []


# ---------------------------------------------------------------- 和绑定接口的判断一致


@pytest.mark.parametrize("tool_status", [s.value for s in ToolStatus])
@pytest.mark.parametrize("mode", [m.value for m in CredentialMode])
@pytest.mark.parametrize("review", [r for r in ReviewStatus])
@pytest.mark.parametrize("enabled", [True, False])
def test_callable_agrees_with_binding_rules(
    tool_status: str, mode: str, review: ReviewStatus, enabled: bool
) -> None:
    world = World()
    tool = world.add_tool(status=tool_status, credential_mode=mode)
    row = world.add_operation(tool, "op", status=review, enabled=enabled)
    binding = world.add_binding(tool, operations=["op"])
    bound = BoundTool(binding, tool)
    bound_op = BoundOperation(binding.id, "op", "f", row)

    expected = binding_issue(tool, binding) is None and operation_issue(row) is None

    assert is_callable(bound, bound_op) is expected
