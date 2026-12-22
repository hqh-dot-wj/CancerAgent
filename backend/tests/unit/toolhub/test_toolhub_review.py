"""操作的列表、复核与开关（不连数据库，docs/design/toolhub-v1.md 第 3.5、3.6、9.2、11 节）。

- 可调用的操作：工具启用、复核通过而且启用着；字段取自复核过的定义，title 依次取 title、
  annotations.title、操作名，description 去掉零宽和双向控制字符，output_schema 的根不是对象时
  包一层 {"value": …}；有 tool.read 或对工具有 use 的都能看；
- 全部操作（catalog）、复核抽屉（detail）要 tool.manage；detail 给原文；
- 复核：哈希不是当前的、操作已移除，409 OPERATION_CHANGED 并记失败审计；通过后已复核定义换成
  当前定义，副作用改了来源变成 admin；
- 改开关：没有变化不记审计；停用时审计里记会受影响的智能体数；成功的写都写 outbox。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.iam.permissions import ResourceType
from app.iam.resources import ResourceRef
from app.toolhub.enums import ReviewStatus, SideEffectSource, ToolStatus
from app.toolhub.tables import InstalledToolTable, ToolOperationTable
from tests.helpers.iam_app import LoggedIn
from tests.helpers.toolhub_admin_app import API, ToolhubAdminApp, build_toolhub_admin_app, reference
from tests.helpers.toolhub_admin_seed import (
    TOOL_TIMEOUT_MS,
    definition,
    make_binding,
    make_link,
    make_operation,
    make_tool,
)

pytestmark = pytest.mark.unit

MANAGE = ("tool.read", "tool.manage")
CHANGED_TOPIC = "toolhub.operations.changed"
ARRAY_OUTPUT = {"type": "array", "items": {"type": "string"}}


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[ToolhubAdminApp]:
    async with build_toolhub_admin_app(test_settings) as built:
        yield built


@pytest.fixture
async def admin(harness: ToolhubAdminApp) -> LoggedIn:
    return await harness.iam.login_as("admin", permissions=MANAGE)


def _seed(harness: ToolhubAdminApp, **tool: Any) -> tuple[InstalledToolTable, dict[str, Any]]:
    """一个工具和五种状态的操作。"""
    row = make_tool(**tool)
    search = definition(
        "search",
        description="查\u200b询\u202e客户",
        output_schema=ARRAY_OUTPUT,
        annotations={"title": "搜索客户", "readOnlyHint": True},
    )
    operations = {
        "off": make_operation(row, "off", position=0, enabled=False),
        "search": make_operation(row, "search", position=1, current_definition=search),
        "create": make_operation(row, "create", position=2, status=ReviewStatus.PENDING),
        "update": make_operation(row, "update", position=3, status=ReviewStatus.CHANGED),
        "gone": make_operation(row, "gone", position=4, status=ReviewStatus.REMOVED),
    }
    harness.memory.add_tool(row, *operations.values())
    return row, operations


def _url(tool: InstalledToolTable, suffix: str = "") -> str:
    return f"{API}/tools/{tool.id}{suffix}"


# ---------------------------------------------------------------- 可调用的操作


async def test_list_operations_only_callable(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    tool, _ = _seed(harness)
    response = await admin.client.get(_url(tool, "/operations"))
    assert response.status_code == HTTPStatus.OK
    (item,) = response.json()
    assert item == {
        "operation": "search",
        "title": "搜索客户",
        "description": "查询客户",
        "input_schema": {"type": "object", "properties": {}},
        "output_schema": {
            "type": "object",
            "properties": {"value": ARRAY_OUTPUT},
            "required": ["value"],
        },
        "side_effect": False,
        "timeout_ms": TOOL_TIMEOUT_MS,
    }


async def test_object_output_schema_is_kept_and_title_falls_back(harness: ToolhubAdminApp) -> None:
    tool = make_tool()
    output = {"properties": {"id": {"type": "string"}}}
    op = make_operation(
        tool, "get.user", current_definition=definition("get.user", output_schema=output)
    )
    harness.memory.add_tool(tool, op)
    reader = await harness.iam.login_as("reader", permissions=["tool.read"])
    (item,) = (await reader.client.get(_url(tool, "/operations"))).json()
    assert item["title"] == "get.user"
    assert item["output_schema"] == output


@pytest.mark.parametrize("status", [ToolStatus.DISABLED, ToolStatus.REVOKED])
async def test_list_operations_is_empty_for_unusable_tools(
    harness: ToolhubAdminApp, admin: LoggedIn, status: ToolStatus
) -> None:
    tool, _ = _seed(harness, status=status.value)
    response = await admin.client.get(_url(tool, "/operations"))
    assert response.status_code == HTTPStatus.OK
    assert response.json() == []


async def test_tool_users_can_list_operations(harness: ToolhubAdminApp) -> None:
    tool, _ = _seed(harness)
    builder = await harness.iam.login_as("builder")
    await harness.grant_tool_use(builder.user, tool)
    # 没有 tool.read 的人走工具的资源守卫，要能解析到这个工具
    ref = ResourceRef(ResourceType.TOOL, tool.id, None, tool.name)
    harness.iam.resolver(ResourceType.TOOL).add(ref)
    response = await builder.client.get(_url(tool, "/operations"))
    assert response.status_code == HTTPStatus.OK
    assert [item["operation"] for item in response.json()] == ["search"]


async def test_list_operations_of_unknown_tool(admin: LoggedIn) -> None:
    response = await admin.client.get(f"{API}/tools/tool_missing/operations")
    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json()["code"] == "TOOL_NOT_FOUND"


# ---------------------------------------------------------------- 全部操作、复核抽屉


async def test_catalog_lists_every_operation(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    tool, operations = _seed(harness)
    operations["update"].warnings = [
        {"code": "suspicious_text", "params": {"kind": "url", "field": "description"}},
        {"code": "not-a-known-code"},
    ]
    response = await admin.client.get(_url(tool, "/catalog"))
    assert response.status_code == HTTPStatus.OK
    items = {item["operation"]: item for item in response.json()}
    assert list(items) == ["off", "search", "create", "update", "gone"]
    assert items["create"]["review_status"] == ReviewStatus.PENDING
    assert items["off"]["enabled"] is False
    assert items["update"]["warnings"] == [
        {"code": "suspicious_text", "params": {"kind": "url", "field": "description"}}
    ]
    assert items["search"]["side_effect_source"] == SideEffectSource.ANNOTATION


async def test_catalog_and_detail_need_manage(harness: ToolhubAdminApp) -> None:
    tool, _ = _seed(harness)
    reader = await harness.iam.login_as("reader", permissions=["tool.read"])
    for path in ("/catalog", "/operations/search"):
        response = await reader.client.get(_url(tool, path))
        assert response.status_code == HTTPStatus.FORBIDDEN, path


async def test_detail_returns_raw_definitions(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    tool, operations = _seed(harness)
    response = await admin.client.get(_url(tool, "/operations/search"))
    assert response.status_code == HTTPStatus.OK
    body = response.json()
    assert body["current_definition"]["description"] == "查\u200b询\u202e客户"
    assert body["current_definition"]["output_schema"] == ARRAY_OUTPUT
    assert body["current_definition"]["annotations"] == {
        "title": "搜索客户",
        "read_only_hint": True,
        "destructive_hint": None,
        "idempotent_hint": None,
        "open_world_hint": None,
    }
    assert body["current_hash"] == operations["search"].current_hash
    changed = (await admin.client.get(_url(tool, "/operations/update"))).json()
    assert changed["approved_definition"]["description"] == "旧的描述"
    assert changed["approved_hash"] != changed["current_hash"]


async def test_detail_of_unknown_operation(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    tool, _ = _seed(harness)
    response = await admin.client.get(_url(tool, "/operations/nope"))
    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json()["code"] == "TOOL_OPERATION_NOT_FOUND"


# ---------------------------------------------------------------- 复核


def _approve_body(row: ToolOperationTable, **overrides: Any) -> dict[str, Any]:
    return {"definition_hash": row.current_hash, "side_effect": True, "enabled": True} | overrides


async def test_approve_with_a_stale_hash(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    tool, operations = _seed(harness)
    row = operations["update"]
    old_hash = row.approved_hash
    body = _approve_body(row, definition_hash=old_hash)
    response = await admin.client.post(_url(tool, "/operations/update/approve"), json=body)
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "OPERATION_CHANGED"
    assert row.review_status == ReviewStatus.CHANGED
    assert row.approved_hash == old_hash
    (failure,) = harness.audit.detached_rows
    assert failure.action == "toolhub.operation.approve"
    assert failure.error_code == "OPERATION_CHANGED"
    assert harness.memory.events == []


async def test_removed_operations_cannot_be_approved(
    harness: ToolhubAdminApp, admin: LoggedIn
) -> None:
    tool, operations = _seed(harness)
    body = _approve_body(operations["gone"])
    response = await admin.client.post(_url(tool, "/operations/gone/approve"), json=body)
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "OPERATION_CHANGED"


async def test_approve_replaces_the_definition(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    tool, operations = _seed(harness)
    row = operations["create"]
    response = await admin.client.post(
        _url(tool, "/operations/create/approve"), json=_approve_body(row)
    )
    assert response.status_code == HTTPStatus.OK
    body = response.json()
    assert body["review_status"] == ReviewStatus.APPROVED
    assert body["side_effect"] is True
    assert body["side_effect_source"] == SideEffectSource.ADMIN
    assert row.approved_definition == row.current_definition
    assert row.approved_hash == row.current_hash
    assert row.approved_by == admin.user.id
    assert row.approved_at is not None
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.operation.approve"
    assert (audit.resource_type, audit.resource_id) == ("tool", tool.id)
    assert audit.summary == {
        "operation": "create",
        "old_hash": None,
        "new_hash": row.current_hash,
        "side_effect": True,
        "enabled": True,
    }
    assert harness.memory.events == [
        (
            CHANGED_TOPIC,
            {"tool_id": tool.id, "operations": [{"name": "create", "review_status": "approved"}]},
        )
    ]


async def test_approve_can_disable_and_keeps_the_annotation_source(
    harness: ToolhubAdminApp, admin: LoggedIn
) -> None:
    tool, operations = _seed(harness)
    row = operations["update"]
    body = _approve_body(row, side_effect=False, enabled=False)
    response = await admin.client.post(_url(tool, "/operations/update/approve"), json=body)
    assert response.status_code == HTTPStatus.OK
    assert response.json()["enabled"] is False
    assert row.side_effect_source == SideEffectSource.ANNOTATION
    assert row.review_status == ReviewStatus.APPROVED
    # 停用的操作不在可调用列表里
    names = [
        item["operation"] for item in (await admin.client.get(_url(tool, "/operations"))).json()
    ]
    assert names == ["search"]


async def test_approve_unknown_operation(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    tool, operations = _seed(harness)
    body = _approve_body(operations["create"])
    response = await admin.client.post(_url(tool, "/operations/nope/approve"), json=body)
    assert response.status_code == HTTPStatus.NOT_FOUND
    assert harness.audit.all_rows() == []


# ---------------------------------------------------------------- 改开关


async def test_changing_side_effect_marks_admin(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    tool, operations = _seed(harness)
    response = await admin.client.patch(
        _url(tool, "/operations/search"), json={"side_effect": True}
    )
    assert response.status_code == HTTPStatus.OK
    assert response.json()["side_effect_source"] == SideEffectSource.ADMIN
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.operation.update"
    assert audit.summary == {
        "operation": "search",
        "changes": {"side_effect": {"old": False, "new": True}},
    }
    assert harness.memory.topics() == [CHANGED_TOPIC]


async def test_unchanged_values_record_nothing(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    tool, _ = _seed(harness)
    body = {"side_effect": False, "enabled": True}
    response = await admin.client.patch(_url(tool, "/operations/search"), json=body)
    assert response.status_code == HTTPStatus.OK
    assert harness.audit.all_rows() == []
    assert harness.memory.events == []


async def test_disabling_counts_affected_agents(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    tool, _ = _seed(harness)
    bindings = [make_binding(tool, uuid.uuid4(), "crm") for _ in range(3)]
    for binding in bindings:
        harness.memory.add_binding(binding, make_link(binding, "search", "crm__search"))
    whole, node, other = bindings
    harness.references.items = [
        # 智能体节点整体使用、工具节点用到这个操作的算；只用别的操作的不算
        reference(whole.id, whole.agent_id),
        reference(node.id, node.agent_id, operations=("search",)),
        reference(other.id, other.agent_id, operations=("other",)),
    ]
    response = await admin.client.patch(_url(tool, "/operations/search"), json={"enabled": False})
    assert response.status_code == HTTPStatus.OK
    (audit,) = harness.audit.rows
    assert audit.summary["affected_agents"] == 2


async def test_update_rejects_nulls_and_needs_manage(
    harness: ToolhubAdminApp, admin: LoggedIn
) -> None:
    tool, _ = _seed(harness)
    response = await admin.client.patch(_url(tool, "/operations/search"), json={"enabled": None})
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    reader = await harness.iam.login_as("reader", permissions=["tool.read"])
    response = await reader.client.patch(_url(tool, "/operations/search"), json={"enabled": False})
    assert response.status_code == HTTPStatus.FORBIDDEN
