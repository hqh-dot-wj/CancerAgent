"""绑定的新建与列表（不连数据库，docs/design/toolhub-v1.md 第 2.7、6、7.1、7.2、9.2 节）。

- 新建：201，响应头 ETag 等于响应体的 etag；别名不填时按工具名生成，函数名按工具里的顺序分；
  有副作用的操作一律要确认；
- 依次拒绝：工具不存在 404、对工具没有 use 403 TOOL_NOT_USABLE（记拒绝审计）、工具停用或吊销
  409 TOOL_DISABLED、凭据不合工具的写法 400、一个操作也没选 400、操作不能调用 400、数量到了 20 个
  409、别名重复 409；400、409 记失败审计；
- 凭据只写不读：密文按 tool_binding_secret:{id} 加密，响应只有 configured 和 hint；
- Idempotency-Key：同样的请求体回放第一次的结果；换了令牌算不同的请求体；
- 列表：available、unavailable_code 按 2.7 算，先看工具和凭据，再看操作。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest

from app.core.config import Settings
from app.iam.permissions import Level
from app.toolhub.enums import AuthKind, ReviewStatus, ToolStatus
from app.toolhub.tables import BINDINGS_PER_AGENT_MAX
from tests.helpers.toolhub_admin_app import ToolhubAdminApp, build_toolhub_admin_app
from tests.helpers.toolhub_admin_seed import make_binding, make_link, make_tool
from tests.helpers.toolhub_bindings_support import (
    ALIAS,
    OTHER_TOKEN,
    TOKEN,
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


def _codes(body: dict[str, object]) -> object:
    return body["code"]


# ---------------------------------------------------------------- 新建


async def test_create_generates_alias_and_function_names(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    builder = await builder_of(harness, tool)
    body = create_body(tool, "update", "search")
    response = await builder.client.post(builder.url(), json=body)
    assert response.status_code == HTTPStatus.CREATED
    out = response.json()
    assert response.headers["ETag"] == out["etag"]
    assert out["alias"] == ALIAS
    assert out["tool"]["name"] == tool.name
    assert [(op["operation"], op["function_name"]) for op in out["operations"]] == [
        ("search", f"{ALIAS}__search"),
        ("update", f"{ALIAS}__update"),
    ]
    assert all(op["available"] and op["unavailable_code"] is None for op in out["operations"])
    assert out["credential"] == {"configured": False, "hint": None}
    assert out["rate_limit_per_minute"] is None
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.binding.create"
    assert (audit.resource_type, audit.resource_id) == ("agent", str(builder.agent_id))
    assert audit.summary["binding_id"] == out["id"]
    assert audit.summary["function_names"] == [f"{ALIAS}__search", f"{ALIAS}__update"]
    assert harness.memory.events == [
        (
            CHANGED_TOPIC,
            {"binding_id": out["id"], "agent_id": str(builder.agent_id), "deleted": False},
        )
    ]
    assert harness.memory.binding_links(out["id"]) == {
        "search": f"{ALIAS}__search",
        "update": f"{ALIAS}__update",
    }


async def test_side_effects_always_need_confirmation(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    builder = await builder_of(harness, tool)
    body = create_body(tool, "search", "create.order")
    out = (await builder.client.post(builder.url(), json=body)).json()
    confirm = {op["operation"]: op["requires_confirmation"] for op in out["operations"]}
    assert confirm == {"search": False, "create.order": True}
    body = create_body(tool, "search", alias="strict", require_confirmation=True)
    out = (await builder.client.post(builder.url(), json=body)).json()
    assert [op["requires_confirmation"] for op in out["operations"]] == [True]


async def test_generated_aliases_skip_taken_ones(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    builder = await builder_of(harness, tool)
    first = (await builder.client.post(builder.url(), json=create_body(tool))).json()
    second = (await builder.client.post(builder.url(), json=create_body(tool))).json()
    assert (first["alias"], second["alias"]) == (ALIAS, f"{ALIAS}2")
    assert second["operations"][0]["function_name"] == f"{ALIAS}2__search"


async def test_tools_without_ascii_names_get_tool_n(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness, name="客户管理")
    builder = await builder_of(harness, tool)
    out = (await builder.client.post(builder.url(), json=create_body(tool))).json()
    assert out["alias"] == "tool1"


async def test_given_alias_must_be_free(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    builder = await builder_of(harness, tool)
    body = create_body(tool, alias="crm")
    assert (await builder.client.post(builder.url(), json=body)).status_code == HTTPStatus.CREATED
    response = await builder.client.post(builder.url(), json=body)
    assert response.status_code == HTTPStatus.CONFLICT
    assert _codes(response.json()) == "BINDING_ALIAS_DUPLICATE"
    (failure,) = harness.audit.detached_rows
    assert (failure.action, failure.error_code) == (
        "toolhub.binding.create",
        "BINDING_ALIAS_DUPLICATE",
    )


async def test_unknown_tool(harness: ToolhubAdminApp) -> None:
    builder = await builder_of(harness)
    body = {"tool_id": "tool_missing", "enabled_operations": ["search"]}
    response = await builder.client.post(builder.url(), json=body)
    assert response.status_code == HTTPStatus.NOT_FOUND
    assert _codes(response.json()) == "TOOL_NOT_FOUND"


async def test_tool_use_is_checked_in_the_service(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    builder = await builder_of(harness)
    response = await builder.client.post(builder.url(), json=create_body(tool))
    assert response.status_code == HTTPStatus.FORBIDDEN
    assert _codes(response.json()) == "TOOL_NOT_USABLE"
    (denied,) = harness.audit.detached_rows
    assert (denied.action, denied.error_code) == ("authz.denied", "TOOL_NOT_USABLE")
    assert (denied.resource_type, denied.resource_id) == ("tool", tool.id)
    assert harness.memory.bindings == {}


async def test_tool_managers_can_bind_without_a_grant(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    manager = await harness.iam.login_as("manager", permissions=["tool.manage"])
    agent_id = harness.add_agent(manager.user)
    url = f"/api/admin/v1/agents/{agent_id}/tool-bindings"
    response = await manager.client.post(url, json=create_body(tool))
    assert response.status_code == HTTPStatus.CREATED


@pytest.mark.parametrize("status", [ToolStatus.DISABLED, ToolStatus.REVOKED])
async def test_tool_must_be_enabled(harness: ToolhubAdminApp, status: ToolStatus) -> None:
    tool, _ = seed_tool(harness, status=status.value)
    builder = await builder_of(harness, tool)
    response = await builder.client.post(builder.url(), json=create_body(tool))
    assert response.status_code == HTTPStatus.CONFLICT
    assert _codes(response.json()) == "TOOL_DISABLED"
    (failure,) = harness.audit.detached_rows
    assert failure.error_code == "TOOL_DISABLED"


async def test_operations_must_be_callable(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    builder = await builder_of(harness, tool)
    body = create_body(tool, "search", "pending", "off", "missing")
    response = await builder.client.post(builder.url(), json=body)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    problem = response.json()
    assert problem["code"] == "TOOL_OPERATION_NOT_CALLABLE"
    assert problem["detail"] == "不能调用：pending、off、missing"


@pytest.mark.parametrize("chosen", [{}, {"enabled_operations": []}], ids=["missing", "empty"])
async def test_at_least_one_operation_is_chosen(
    harness: ToolhubAdminApp, chosen: dict[str, object]
) -> None:
    tool, _ = seed_tool(harness)
    builder = await builder_of(harness, tool)
    response = await builder.client.post(builder.url(), json={"tool_id": tool.id} | chosen)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert _codes(response.json()) == "TOOL_OPERATIONS_REQUIRED"
    (failure,) = harness.audit.detached_rows
    assert failure.error_code == "TOOL_OPERATIONS_REQUIRED"
    assert harness.memory.bindings == {}


async def test_shared_tools_take_no_credential(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    builder = await builder_of(harness, tool)
    body = create_body(tool, config_override=bearer())
    response = await builder.client.post(builder.url(), json=body)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert _codes(response.json()) == "CREDENTIAL_MODE_MISMATCH"
    assert TOKEN not in response.text


async def test_per_binding_tools_need_a_credential(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness, **per_binding())
    builder = await builder_of(harness, tool)
    response = await builder.client.post(builder.url(), json=create_body(tool))
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert _codes(response.json()) == "CREDENTIAL_MODE_MISMATCH"


async def test_bearer_credentials_are_write_only(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness, **per_binding())
    builder = await builder_of(harness, tool)
    body = create_body(tool, config_override=bearer())
    response = await builder.client.post(builder.url(), json=body)
    assert response.status_code == HTTPStatus.CREATED
    out = response.json()
    assert out["credential"] == {"configured": True, "hint": "Bearer sk-li...456"}
    assert TOKEN not in response.text
    assert harness.binding_secret(out["id"]) == TOKEN
    row = harness.memory.bindings[out["id"]]
    assert row.config_override == {}
    assert TOKEN not in json.dumps([dict(r.summary) for r in harness.audit.all_rows()])


async def test_header_credentials_follow_the_tool_names(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness, **per_binding(AuthKind.HEADERS))
    builder = await builder_of(harness, tool)
    headers = {"x-api-key": "key-0123456789", "X-TENANT": "tenant-42"}
    body = create_body(tool, config_override={"credential": {"headers": headers}})
    response = await builder.client.post(builder.url(), json=body)
    assert response.status_code == HTTPStatus.CREATED
    out = response.json()
    assert out["credential"]["hint"] == "X-Api-Key: key-0...789, X-Tenant: tenan...-42"
    stored = json.loads(harness.binding_secret(out["id"]) or "{}")
    assert stored == {"X-Api-Key": "key-0123456789", "X-Tenant": "tenant-42"}


@pytest.mark.parametrize(
    "credential",
    [
        {"headers": {"X-Api-Key": "key-0123456789"}},
        {"headers": {"X-Api-Key": "a", "X-Other": "b"}},
        {"token": TOKEN},
    ],
)
async def test_header_credentials_must_match(
    harness: ToolhubAdminApp, credential: dict[str, object]
) -> None:
    tool, _ = seed_tool(harness, **per_binding(AuthKind.HEADERS))
    builder = await builder_of(harness, tool)
    body = create_body(tool, config_override={"credential": credential})
    response = await builder.client.post(builder.url(), json=body)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert _codes(response.json()) == "CREDENTIAL_KIND_MISMATCH"


async def test_header_names_are_checked(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness, **per_binding(AuthKind.HEADERS))
    builder = await builder_of(harness, tool)
    credential = {"headers": {"X-Api-Key": "a", "Proxy-Authorization": "b"}}
    body = create_body(tool, config_override={"credential": credential})
    response = await builder.client.post(builder.url(), json=body)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert _codes(response.json()) == "HEADER_NOT_ALLOWED"


async def test_bindings_per_agent_are_limited(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    builder = await builder_of(harness, tool)
    for index in range(BINDINGS_PER_AGENT_MAX):
        harness.memory.add_binding(make_binding(tool, builder.agent_id, f"b{index}"))
    response = await builder.client.post(builder.url(), json=create_body(tool))
    assert response.status_code == HTTPStatus.CONFLICT
    assert _codes(response.json()) == "TOOL_BINDING_LIMIT"
    assert harness.memory.agent_locks == [builder.agent_id]


async def test_idempotent_create(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness, **per_binding())
    builder = await builder_of(harness, tool)
    headers = {"Idempotency-Key": "bind-once"}
    body = create_body(tool, config_override=bearer())
    first = await builder.client.post(builder.url(), json=body, headers=headers)
    again = await builder.client.post(builder.url(), json=body, headers=headers)
    assert first.status_code == again.status_code == HTTPStatus.CREATED
    assert first.json() == again.json()
    assert len(harness.memory.bindings) == 1
    assert harness.memory.commits == 1
    # 只换了令牌：model_dump 里都是 ******，指纹要用密钥本身算
    other = create_body(tool, config_override=bearer(OTHER_TOKEN))
    response = await builder.client.post(builder.url(), json=other, headers=headers)
    assert response.status_code == HTTPStatus.CONFLICT
    assert _codes(response.json()) == "IDEMPOTENCY_KEY_CONFLICT"


async def test_idempotency_keys_are_scoped_to_the_agent(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    builder = await builder_of(harness, tool)
    second_agent = harness.add_agent(builder.logged.user, "第二个")
    headers = {"Idempotency-Key": "same-key"}
    body = create_body(tool)
    first = await builder.client.post(builder.url(), json=body, headers=headers)
    url = f"/api/admin/v1/agents/{second_agent}/tool-bindings"
    second = await builder.client.post(url, json=body, headers=headers)
    assert first.status_code == second.status_code == HTTPStatus.CREATED
    assert first.json()["id"] != second.json()["id"]


# ---------------------------------------------------------------- 列表与能不能调用


async def test_list_reports_availability(harness: ToolhubAdminApp) -> None:
    tool, operations = seed_tool(harness)
    builder = await builder_of(harness, tool)
    binding = make_binding(tool, builder.agent_id, "crm")
    names = ("search", "update", "off", "pending")
    harness.memory.add_binding(binding, *(make_link(binding, op, f"crm__{op}") for op in names))
    operations["update"].review_status = ReviewStatus.REMOVED.value
    response = await builder.client.get(builder.url())
    assert response.status_code == HTTPStatus.OK
    (item,) = response.json()
    codes = {op["operation"]: op["unavailable_code"] for op in item["operations"]}
    assert codes == {
        "search": None,
        "update": "TOOL_OPERATION_REMOVED",
        "pending": "TOOL_OPERATION_PENDING_REVIEW",
        "off": "TOOL_DISABLED",
    }
    assert [op["operation"] for op in item["operations"]] == ["search", "update", "pending", "off"]


@pytest.mark.parametrize(
    ("tool_columns", "code"),
    [
        ({"status": ToolStatus.DISABLED.value}, "TOOL_DISABLED"),
        ({"status": ToolStatus.REVOKED.value}, "TOOL_REVOKED"),
        (per_binding(), "CREDENTIAL_NOT_FOUND"),
    ],
)
async def test_tool_level_problems_come_first(
    harness: ToolhubAdminApp, tool_columns: dict[str, object], code: str
) -> None:
    tool, _ = seed_tool(harness, **tool_columns)
    builder = await builder_of(harness, tool)
    binding = make_binding(tool, builder.agent_id, "crm")
    links = (make_link(binding, "search", "crm__search"), make_link(binding, "off", "crm__off"))
    harness.memory.add_binding(binding, *links)
    (item,) = (await builder.client.get(builder.url())).json()
    assert {op["unavailable_code"] for op in item["operations"]} == {code}
    assert not any(op["available"] for op in item["operations"])


async def test_list_is_per_agent_and_ordered(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    builder = await builder_of(harness, tool)
    other = make_tool()
    harness.memory.add_tool(other)
    first = make_binding(tool, builder.agent_id, "first")
    second = make_binding(other, builder.agent_id, "second")
    foreign = make_binding(tool, harness.add_agent(builder.logged.user, "别的"), "foreign")
    for row in (second, foreign, first):
        harness.memory.add_binding(row)
    second.created_at = first.created_at.replace(year=first.created_at.year + 1)
    items = (await builder.client.get(builder.url())).json()
    assert [item["alias"] for item in items] == ["first", "second"]
    assert len({item["etag"] for item in items}) == len(items)


async def test_viewers_can_list_but_not_create(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    owner = await builder_of(harness, tool)
    viewer = await harness.iam.login_as("viewer")
    await harness.grant_agent(viewer.user, owner.agent_id, Level.VIEW)
    await harness.grant_tool_use(viewer.user, tool)
    assert (await viewer.client.get(owner.url())).status_code == HTTPStatus.OK
    response = await viewer.client.post(owner.url(), json=create_body(tool))
    assert response.status_code == HTTPStatus.FORBIDDEN
