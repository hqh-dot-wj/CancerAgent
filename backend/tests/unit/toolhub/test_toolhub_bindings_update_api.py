"""绑定的修改与删除（不连数据库，docs/design/toolhub-v1.md 第 7.1、7.3、9.2 节）。

- If-Match：不带 428，和当前的不一致 412；alias、tool_id 不能改（422）；
- 加的操作要可调用（工具停用时不能加），全去掉 400 TOOL_OPERATIONS_REQUIRED；去掉线上版本的工具节点
  还在用的操作 409 TOOL_BINDING_IN_USE，只被智能体节点整体使用的照样允许；这次去掉的函数名不在同
  一次修改里复用；
- 凭据：更换只换密文和提示；config_override.credential 显式传 null 是清空；shared 的工具不能带；
- 没有任何变化时不加 version、不记审计；有变化时 version 加 1，审计记增减和新旧值；
- 删除：线上版本还引用时 409（带 references）并记失败审计；否则连同绑定的操作一起删掉。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.toolhub.enums import ToolStatus
from app.toolhub.tables import InstalledToolTable, ToolBindingTable
from tests.helpers.toolhub_admin_app import ToolhubAdminApp, build_toolhub_admin_app, reference
from tests.helpers.toolhub_admin_seed import make_binding, make_link, make_operation
from tests.helpers.toolhub_bindings_support import (
    OTHER_TOKEN,
    TOKEN,
    Builder,
    bearer,
    builder_of,
    create_body,
    per_binding,
    seed_tool,
)

pytestmark = pytest.mark.unit

CHANGED_TOPIC = "toolhub.binding.changed"


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[ToolhubAdminApp]:
    async with build_toolhub_admin_app(test_settings) as built:
        yield built


async def _created(
    harness: ToolhubAdminApp, **tool_columns: Any
) -> tuple[Builder, InstalledToolTable, dict[str, Any]]:
    tool, _ = seed_tool(harness, **tool_columns)
    builder = await builder_of(harness, tool)
    override = bearer() if tool_columns else {}
    body = create_body(tool, "search", config_override=override)
    response = await builder.client.post(builder.url(), json=body)
    assert response.status_code == HTTPStatus.CREATED, response.text
    harness.audit.rows.clear()
    harness.memory.events.clear()
    return builder, tool, response.json()


async def _patch(
    builder: Builder, out: dict[str, Any], body: dict[str, Any], etag: str | None = None
) -> Any:
    headers = {"If-Match": etag or out["etag"]}
    return await builder.client.patch(builder.url(f"/{out['id']}"), json=body, headers=headers)


def _row(harness: ToolhubAdminApp, out: dict[str, Any]) -> ToolBindingTable:
    return harness.memory.bindings[out["id"]]


# ---------------------------------------------------------------- 并发与字段


async def test_update_needs_if_match(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness)
    url = builder.url(f"/{out['id']}")
    missing = await builder.client.patch(url, json={"require_confirmation": True})
    assert missing.status_code == HTTPStatus.PRECONDITION_REQUIRED
    stale = await builder.client.patch(
        url, json={"require_confirmation": True}, headers={"If-Match": '"stale"'}
    )
    assert stale.status_code == HTTPStatus.PRECONDITION_FAILED
    assert stale.json()["code"] == "ETAG_MISMATCH"


@pytest.mark.parametrize("field", [{"alias": "other"}, {"tool_id": "tool_other"}])
async def test_alias_and_tool_cannot_change(
    harness: ToolhubAdminApp, field: dict[str, str]
) -> None:
    builder, _, out = await _created(harness)
    response = await _patch(builder, out, field)
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


async def test_unknown_binding(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness)
    response = await _patch(builder, out | {"id": "bind_missing"}, {"require_confirmation": True})
    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json()["code"] == "TOOL_BINDING_NOT_FOUND"


async def test_noop_update_keeps_the_version(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness)
    body = {"enabled_operations": ["search"], "require_confirmation": False, "config_override": {}}
    response = await _patch(builder, out, body)
    assert response.status_code == HTTPStatus.OK
    assert response.json()["etag"] == out["etag"]
    assert response.headers["ETag"] == out["etag"]
    assert harness.audit.all_rows() == []
    assert harness.memory.events == []


async def test_settings_change(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness)
    response = await _patch(
        builder, out, {"require_confirmation": True, "rate_limit_per_minute": 60}
    )
    assert response.status_code == HTTPStatus.OK
    changed = response.json()
    assert changed["etag"] != out["etag"]
    assert response.headers["ETag"] == changed["etag"]
    assert changed["rate_limit_per_minute"] == 60
    assert changed["operations"][0]["requires_confirmation"] is True
    assert _row(harness, out).version == 2
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.binding.update"
    assert audit.summary["changes"] == {
        "require_confirmation": {"old": False, "new": True},
        "rate_limit_per_minute": {"old": None, "new": 60},
    }
    assert harness.memory.topics() == [CHANGED_TOPIC]
    cleared = await _patch(builder, changed, {"rate_limit_per_minute": None})
    assert cleared.json()["rate_limit_per_minute"] is None


# ---------------------------------------------------------------- 操作的增减


async def test_add_and_remove_operations(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness)
    body = {"enabled_operations": ["update", "create.order"]}
    response = await _patch(builder, out, body)
    assert response.status_code == HTTPStatus.OK
    names = [(op["operation"], op["function_name"]) for op in response.json()["operations"]]
    alias = out["alias"]
    assert names == [("create.order", f"{alias}__create_order"), ("update", f"{alias}__update")]
    assert harness.memory.binding_links(out["id"]) == dict(names)
    (audit,) = harness.audit.rows
    assert audit.summary["changes"] == {
        "operations": {"added": ["create.order", "update"], "removed": ["search"]}
    }


async def test_removed_names_are_not_reused_in_the_same_update(harness: ToolhubAdminApp) -> None:
    builder, tool, out = await _created(harness)
    for position, name in enumerate(("a.b", "a_b"), start=10):
        harness.memory.operations.append(make_operation(tool, name, position=position))
    first = await _patch(builder, out, {"enabled_operations": ["a.b"]})
    assert first.status_code == HTTPStatus.OK
    second = await _patch(builder, first.json(), {"enabled_operations": ["a_b"]})
    (operation,) = second.json()["operations"]
    alias = out["alias"]
    assert operation["function_name"].startswith(f"{alias}__a_b_")
    assert operation["function_name"] != f"{alias}__a_b"


async def test_added_operations_must_be_callable(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness)
    response = await _patch(builder, out, {"enabled_operations": ["search", "pending"]})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "TOOL_OPERATION_NOT_CALLABLE"
    (failure,) = harness.audit.detached_rows
    assert (failure.action, failure.error_code) == (
        "toolhub.binding.update",
        "TOOL_OPERATION_NOT_CALLABLE",
    )


async def test_the_last_operation_cannot_be_removed(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness)
    response = await _patch(builder, out, {"enabled_operations": []})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "TOOL_OPERATIONS_REQUIRED"
    assert set(harness.memory.binding_links(out["id"])) == {"search"}
    (failure,) = harness.audit.detached_rows
    assert failure.error_code == "TOOL_OPERATIONS_REQUIRED"


async def test_disabled_tools_only_lose_operations(harness: ToolhubAdminApp) -> None:
    builder, tool, out = await _created(harness)
    first = await _patch(builder, out, {"enabled_operations": ["search", "update"]})
    tool.status = ToolStatus.DISABLED.value
    adding = await _patch(
        builder, first.json(), {"enabled_operations": ["search", "update", "create.order"]}
    )
    assert adding.status_code == HTTPStatus.CONFLICT
    assert adding.json()["code"] == "TOOL_DISABLED"
    removing = await _patch(builder, first.json(), {"enabled_operations": ["search"]})
    assert removing.status_code == HTTPStatus.OK


async def test_operations_used_by_tool_nodes_stay(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness)
    first = (await _patch(builder, out, {"enabled_operations": ["search", "update"]})).json()
    harness.references.items = [
        reference(out["id"], builder.agent_id, operations=("search",)),
        reference(out["id"], builder.agent_id, operations=("update",)),
    ]
    response = await _patch(builder, first, {"enabled_operations": ["update"]})
    assert response.status_code == HTTPStatus.CONFLICT
    problem = response.json()
    assert problem["code"] == "TOOL_BINDING_IN_USE"
    assert [item["operations"] for item in problem["references"]] == [["search"]]
    assert set(harness.memory.binding_links(out["id"])) == {"search", "update"}
    (failure,) = harness.audit.detached_rows
    assert failure.error_code == "TOOL_BINDING_IN_USE"


async def test_agent_nodes_do_not_pin_operations(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness)
    first = (await _patch(builder, out, {"enabled_operations": ["search", "update"]})).json()
    harness.references.items = [reference(out["id"], builder.agent_id)]
    response = await _patch(builder, first, {"enabled_operations": ["update"]})
    assert response.status_code == HTTPStatus.OK


# ---------------------------------------------------------------- 凭据


async def test_replace_and_clear_the_credential(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness, **per_binding())
    replaced = await _patch(builder, out, {"config_override": bearer(OTHER_TOKEN)})
    assert replaced.status_code == HTTPStatus.OK
    assert replaced.json()["credential"] == {"configured": True, "hint": "Bearer sk-li...654"}
    assert harness.binding_secret(out["id"]) == OTHER_TOKEN
    (audit,) = harness.audit.rows
    assert audit.summary["changes"] == {
        "credential": {"old_hint": "Bearer sk-li...456", "new_hint": "Bearer sk-li...654"}
    }
    cleared = await _patch(builder, replaced.json(), {"config_override": {"credential": None}})
    body = cleared.json()
    assert body["credential"] == {"configured": False, "hint": None}
    assert body["operations"][0]["unavailable_code"] == "CREDENTIAL_NOT_FOUND"
    assert harness.binding_secret(out["id"]) is None
    assert TOKEN not in replaced.text + cleared.text


async def test_empty_override_keeps_the_credential(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness, **per_binding())
    response = await _patch(builder, out, {"config_override": {}})
    assert response.json()["credential"]["configured"] is True
    assert harness.audit.all_rows() == []


async def test_shared_tools_reject_binding_credentials(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness)
    response = await _patch(builder, out, {"config_override": bearer()})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "CREDENTIAL_MODE_MISMATCH"


# ---------------------------------------------------------------- 删除


async def test_delete_referenced_binding(harness: ToolhubAdminApp) -> None:
    builder, _, out = await _created(harness)
    harness.references.items = [reference(out["id"], builder.agent_id)]
    response = await builder.client.delete(builder.url(f"/{out['id']}"))
    assert response.status_code == HTTPStatus.CONFLICT
    problem = response.json()
    assert problem["code"] == "TOOL_BINDING_IN_USE"
    assert problem["references"][0]["target_id"] == out["id"]
    assert out["id"] in harness.memory.bindings
    (failure,) = harness.audit.detached_rows
    assert (failure.action, failure.error_code) == ("toolhub.binding.delete", "TOOL_BINDING_IN_USE")


async def test_delete_binding(harness: ToolhubAdminApp) -> None:
    builder, tool, out = await _created(harness)
    response = await builder.client.delete(builder.url(f"/{out['id']}"))
    assert response.status_code == HTTPStatus.NO_CONTENT
    assert harness.memory.bindings == {}
    assert harness.memory.links == {}
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.binding.delete"
    assert audit.summary == {
        "binding_id": out["id"],
        "tool_id": tool.id,
        "tool_name": tool.name,
        "alias": out["alias"],
        "operations": ["search"],
    }
    assert harness.memory.events == [
        (
            CHANGED_TOPIC,
            {"binding_id": out["id"], "agent_id": str(builder.agent_id), "deleted": True},
        )
    ]
    again = await builder.client.delete(builder.url(f"/{out['id']}"))
    assert again.status_code == HTTPStatus.NOT_FOUND


async def test_only_the_bindings_own_links_are_removed(harness: ToolhubAdminApp) -> None:
    builder, tool, out = await _created(harness)
    other = make_binding(tool, builder.agent_id, "other")
    harness.memory.add_binding(other, make_link(other, "search", "other__search"))
    await builder.client.delete(builder.url(f"/{out['id']}"))
    assert list(harness.memory.links) == [(other.id, "search")]
