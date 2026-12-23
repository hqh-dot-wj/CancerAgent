"""函数工具的绑定（不连数据库，docs/design/executor-v1.md 10.4，toolhub-v1.md 第 7 节）。

- 函数工具只有一个操作：发布过才能绑，enabled_operations 就是这一个；
- 函数工具的绑定不能带 credential；config、secrets 只给 per_binding 的函数工具（shared 的 400
  CREDENTIAL_MODE_MISMATCH），MCP 工具的绑定带了 400 CREDENTIAL_KIND_MISMATCH；
- 按当前版本的 config_schema 校验：不合 400 FUNCTION_CONFIG_INVALID（路径相对请求体），密钥太短
  400 SECRET_TOO_SHORT；config 存进 config_override，secrets 加密（AAD 是绑定 ID）、只留提示；
- 修改：config 整份替换，secrets 给值的改、给 null 的清、没给的不动；存着的解不开时当作没有旧值，
  照样能重新填；
- per_binding 的函数工具的绑定在响应里带 function_config；审计只记配置项名。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.toolhub.enums import CredentialMode
from app.toolhub.execution.secrets import (
    SecretColumn,
    decrypt_secret,
    function_secret_values,
    mask_secret,
)
from app.toolhub.tables import InstalledToolTable
from tests.helpers.toolhub_admin_app import CIPHER, ToolhubAdminApp, build_toolhub_admin_app
from tests.helpers.toolhub_bindings_support import Builder, bearer, builder_of, seed_tool
from tests.helpers.toolhub_function_support import (
    LOST_CIPHER,
    OTHER_SECRET_VALUE,
    SECRET_VALUE,
    function_draft,
    function_tool,
    published,
    sealed,
    secret_config_schema,
)

pytestmark = pytest.mark.unit

PER_BINDING = CredentialMode.PER_BINDING.value


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[ToolhubAdminApp]:
    async with build_toolhub_admin_app(test_settings) as built:
        yield built


def _seed(harness: ToolhubAdminApp, **tool_fields: Any) -> InstalledToolTable:
    tool, draft, version, operation = published(config_schema=secret_config_schema(), **tool_fields)
    harness.memory.add_function(tool, draft, version, operation)
    return tool


def _body(tool: InstalledToolTable, **override: Any) -> dict[str, Any]:
    return {"tool_id": tool.id, "enabled_operations": ["run"], "config_override": override}


def _secrets(harness: ToolhubAdminApp, binding_id: str) -> dict[str, str] | None:
    token = harness.memory.bindings[binding_id].secret_enc
    if token is None:
        return None
    plain = decrypt_secret(CIPHER, SecretColumn.BINDING_CREDENTIAL, binding_id, token)
    return function_secret_values(plain)


async def _create(harness: ToolhubAdminApp, builder: Builder, body: dict[str, Any]) -> Any:
    return await builder.client.post(builder.url(), json=body)


async def test_shared_function_tools_bind_their_one_operation(harness: ToolhubAdminApp) -> None:
    tool = _seed(harness)
    builder = await builder_of(harness, tool)
    response = await _create(harness, builder, _body(tool))
    assert response.status_code == HTTPStatus.CREATED, response.text
    out = response.json()
    assert out["tool"]["type"] == "function"
    assert [item["operation"] for item in out["operations"]] == ["run"]
    assert out["operations"][0]["side_effect"] is True
    assert out["credential"] == {"configured": False, "hint": None}
    assert out["function_config"] is None
    with_config = await _create(
        harness, builder, _body(tool, config={"region": "us"}) | {"alias": "b"}
    )
    assert with_config.status_code == HTTPStatus.BAD_REQUEST
    assert with_config.json()["code"] == "CREDENTIAL_MODE_MISMATCH"


async def test_unpublished_function_tools_have_nothing_to_bind(harness: ToolhubAdminApp) -> None:
    tool = function_tool()
    harness.memory.add_function(tool, function_draft(tool))
    builder = await builder_of(harness, tool)
    response = await _create(harness, builder, _body(tool))
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "TOOL_OPERATION_NOT_CALLABLE"
    assert harness.memory.bindings == {}


async def test_function_bindings_cannot_carry_a_credential(harness: ToolhubAdminApp) -> None:
    tool = _seed(harness, credential_mode=PER_BINDING)
    builder = await builder_of(harness, tool)
    response = await _create(harness, builder, _body(tool, **bearer()))
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "CREDENTIAL_KIND_MISMATCH"
    assert harness.memory.bindings == {}


async def test_mcp_bindings_cannot_carry_function_config(harness: ToolhubAdminApp) -> None:
    tool, _ = seed_tool(harness)
    builder = await builder_of(harness, tool)
    body = {"tool_id": tool.id, "enabled_operations": ["search"]}
    response = await _create(harness, builder, body | {"config_override": {"config": {"a": 1}}})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "CREDENTIAL_KIND_MISMATCH"


async def test_per_binding_config_is_stored_on_the_binding(harness: ToolhubAdminApp) -> None:
    tool = _seed(harness, credential_mode=PER_BINDING)
    builder = await builder_of(harness, tool)
    override = {"config": {"region": "us"}, "secrets": {"api_key": SECRET_VALUE}}
    response = await _create(harness, builder, _body(tool, **override))
    assert response.status_code == HTTPStatus.CREATED, response.text
    out = response.json()
    assert out["function_config"] == {
        "config_schema": secret_config_schema(),
        "config": {"region": "us"},
        "secret_hints": {"api_key": mask_secret(SECRET_VALUE)},
        "missing": [],
    }
    assert out["credential"]["configured"] is False
    assert SECRET_VALUE not in response.text
    binding = harness.memory.bindings[out["id"]]
    assert binding.config_override == {"region": "us"}
    assert _secrets(harness, binding.id) == {"api_key": SECRET_VALUE}
    (audit,) = harness.audit.rows
    assert (audit.summary["config_items"], audit.summary["secret_items"]) == (
        ["region"],
        ["api_key"],
    )
    assert SECRET_VALUE not in str(audit.summary)
    listed = await builder.client.get(builder.url())
    assert listed.json()[0]["function_config"]["missing"] == []


async def test_per_binding_values_are_validated(harness: ToolhubAdminApp) -> None:
    tool = _seed(harness, credential_mode=PER_BINDING)
    builder = await builder_of(harness, tool)
    bad = await _create(harness, builder, _body(tool, config={"limit": "ten"}))
    assert bad.status_code == HTTPStatus.BAD_REQUEST
    problem = bad.json()
    assert problem["code"] == "FUNCTION_CONFIG_INVALID"
    assert [issue["path"] for issue in problem["issues"]] == ["/config_override/config/limit"]
    short = await _create(harness, builder, _body(tool, secrets={"api_key": "short"}))
    assert short.status_code == HTTPStatus.BAD_REQUEST
    assert short.json()["code"] == "SECRET_TOO_SHORT"
    # 不要求必填项都填上：缺的在 missing 里，调用时不可用
    empty = await _create(harness, builder, _body(tool))
    assert empty.status_code == HTTPStatus.CREATED
    assert empty.json()["function_config"]["missing"] == ["api_key"]


async def test_updates_replace_config_and_patch_secrets(harness: ToolhubAdminApp) -> None:
    tool = _seed(harness, credential_mode=PER_BINDING)
    builder = await builder_of(harness, tool)
    override = {"config": {"region": "us"}, "secrets": {"api_key": SECRET_VALUE}}
    created = (await _create(harness, builder, _body(tool, **override))).json()
    url = builder.url(f"/{created['id']}")

    async def patch(etag: str, **change: Any) -> Any:
        body = {"config_override": change}
        return await builder.client.patch(url, json=body, headers={"If-Match": etag})

    config_only = await patch(created["etag"], config={"limit": 2})
    assert config_only.status_code == HTTPStatus.OK, config_only.text
    assert harness.memory.bindings[created["id"]].config_override == {"limit": 2}
    assert _secrets(harness, created["id"]) == {"api_key": SECRET_VALUE}
    replaced = await patch(config_only.json()["etag"], secrets={"api_key": OTHER_SECRET_VALUE})
    assert _secrets(harness, created["id"]) == {"api_key": OTHER_SECRET_VALUE}
    # config 没给就不动
    assert harness.memory.bindings[created["id"]].config_override == {"limit": 2}
    cleared = await patch(replaced.json()["etag"], secrets={"api_key": None})
    assert cleared.status_code == HTTPStatus.OK
    binding = harness.memory.bindings[created["id"]]
    assert (binding.secret_enc, binding.secret_hints) == (None, {})
    assert cleared.json()["function_config"]["missing"] == ["api_key"]
    assert SECRET_VALUE not in str([row.summary for row in harness.audit.rows])


async def test_unreadable_secrets_on_a_binding_can_be_filled_in_again(
    harness: ToolhubAdminApp, caplog: pytest.LogCaptureFixture
) -> None:
    """改别的、只改 config 时不碰密文；重新填了，解不开的旧值就换掉。"""
    tool = _seed(harness, credential_mode=PER_BINDING)
    builder = await builder_of(harness, tool)
    created = (await _create(harness, builder, _body(tool, config={"region": "us"}))).json()
    binding = harness.memory.bindings[created["id"]]
    old = {"api_key": SECRET_VALUE, "token": SECRET_VALUE}
    binding.secret_enc, binding.secret_hints = sealed(
        LOST_CIPHER, SecretColumn.BINDING_CREDENTIAL, binding.id, old
    )
    before = binding.secret_enc
    url = builder.url(f"/{binding.id}")

    async def patch(etag: str, **change: Any) -> Any:
        body = {"config_override": change}
        return await builder.client.patch(url, json=body, headers={"If-Match": etag})

    kept = await patch(created["etag"], config={"region": "eu"})
    assert kept.status_code == HTTPStatus.OK, kept.text
    assert (binding.config_override, binding.secret_enc) == ({"region": "eu"}, before)
    filled = await patch(kept.json()["etag"], secrets={"api_key": OTHER_SECRET_VALUE})
    assert filled.status_code == HTTPStatus.OK, filled.text
    assert filled.json()["function_config"]["missing"] == []
    assert list(binding.secret_hints) == ["api_key"]
    assert _secrets(harness, binding.id) == {"api_key": OTHER_SECRET_VALUE}

    audit = harness.audit.rows[-1]
    assert audit.summary["changes"] == {"secrets": {"set": ["api_key"], "cleared": ["token"]}}
    assert f"toolhub.config.secret_unreadable: tool_binding_secret {binding.id}" in caplog.messages
    logged = caplog.text + str([vars(record) for record in caplog.records])
    assert before not in logged + str([row.summary for row in harness.audit.rows])
