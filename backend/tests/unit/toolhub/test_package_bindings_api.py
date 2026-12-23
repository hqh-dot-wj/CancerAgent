"""从仓库装的工具的绑定接口（不连数据库，docs/design/store-v1.md 7.6、10.2）。

- 技能整体绑定：不选脚本，选了 409 TOOL_TYPE_MISMATCH；不写 tool_binding_operation 行。响应列出当前
  版本的全部脚本，函数名都是 run_skill_script；没有脚本的也能绑；升级以后新的脚本直接就在里面；
- 函数包照旧逐个选操作，至少一个（400 TOOL_OPERATIONS_REQUIRED）；
- per_binding 时，绑定上的配置按当前版本清单的 config 校验，响应里的 config_schema 也取它；密钥加密
  存在绑定上。shared 的不能带配置，credential 只给 MCP 工具。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from http import HTTPStatus
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.toolhub.enums import CredentialMode, ToolStatus
from app.toolhub.execution.secrets import (
    SecretColumn,
    decrypt_secret,
    function_secret_values,
    mask_secret,
)
from app.toolhub.tables import InstalledToolTable
from tests.helpers.agentpkg import (
    SamplePackage,
    config_schema,
    function_package,
    operation,
    script,
    skill_package,
)
from tests.helpers.toolhub_admin_app import CIPHER
from tests.helpers.toolhub_bindings_support import Builder, builder_of, seed_tool
from tests.helpers.toolhub_function_support import (
    SECRET_VALUE,
    published,
    secret_config_schema,
)
from tests.helpers.toolhub_package_app import PackageScene, package_scene

pytestmark = pytest.mark.unit

CREATE = "toolhub.binding.create"
UPDATE = "toolhub.binding.update"
DELETE = "toolhub.binding.delete"
RUN_SKILL_SCRIPT = "run_skill_script"
PER_BINDING = CredentialMode.PER_BINDING.value
SHARED = CredentialMode.SHARED.value


@pytest.fixture
async def scene(test_settings: Settings) -> AsyncIterator[PackageScene]:
    async with package_scene(test_settings) as built:
        yield built


async def _bind(builder: Builder, tool: InstalledToolTable, **body: Any) -> httpx.Response:
    response: httpx.Response = await builder.client.post(
        builder.url(), json={"tool_id": tool.id, **body}
    )
    return response


async def _patch(builder: Builder, out: dict[str, Any], **body: Any) -> httpx.Response:
    headers = {"If-Match": out["etag"]}
    response: httpx.Response = await builder.client.patch(
        builder.url(f"/{out['id']}"), json=body, headers=headers
    )
    return response


async def _listed(builder: Builder) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = (await builder.client.get(builder.url())).json()
    return items


async def _bound_skill(
    scene: PackageScene, package: SamplePackage
) -> tuple[Builder, InstalledToolTable, dict[str, Any]]:
    tool = scene.seed(package).tool
    builder = await builder_of(scene.harness, tool)
    response = await _bind(builder, tool)
    assert response.status_code == HTTPStatus.CREATED, response.text
    return builder, tool, response.json()


# ---------------------------------------------------------------- 技能整体绑定


async def test_a_skill_is_bound_without_choosing_scripts(scene: PackageScene) -> None:
    builder, _, out = await _bound_skill(scene, skill_package())

    assert out["tool"]["type"] == "skill"
    assert [
        (op["operation"], op["function_name"], op["requires_confirmation"], op["available"])
        for op in out["operations"]
    ] == [
        ("check_video", RUN_SKILL_SCRIPT, False, True),
        ("publish", RUN_SKILL_SCRIPT, True, True),
    ]
    assert out["function_config"] is None
    assert scene.memory.links == {}
    (audit,) = scene.successes(CREATE)
    assert (audit.summary["operations"], audit.summary["function_names"]) == ([], [])
    assert await _listed(builder) == [out]


async def test_a_skill_without_scripts_can_be_bound(scene: PackageScene) -> None:
    builder, _, out = await _bound_skill(scene, skill_package(scripts=()))
    assert out["operations"] == []
    assert await _listed(builder) == [out]


async def test_scripts_are_not_chosen_one_by_one(scene: PackageScene) -> None:
    builder, tool, created = await _bound_skill(scene, skill_package())
    chosen = ["check_video"]

    refused = [
        await _bind(builder, tool, enabled_operations=chosen, alias="again"),
        await _patch(builder, created, enabled_operations=chosen),
    ]

    codes = [(response.status_code, response.json()["code"]) for response in refused]
    assert codes == [(409, "TOOL_TYPE_MISMATCH")] * 2
    assert scene.failures() == [(CREATE, "TOOL_TYPE_MISMATCH"), (UPDATE, "TOOL_TYPE_MISMATCH")]
    assert await _listed(builder) == [created]


async def test_changing_a_skill_binding_keeps_every_script(scene: PackageScene) -> None:
    builder, _, created = await _bound_skill(scene, skill_package())

    response = await _patch(builder, created, enabled_operations=[], require_confirmation=True)

    assert response.status_code == HTTPStatus.OK, response.text
    confirm = {op["operation"]: op["requires_confirmation"] for op in response.json()["operations"]}
    assert confirm == {"check_video": True, "publish": True}
    (audit,) = scene.successes(UPDATE)
    assert audit.summary["changes"] == {"require_confirmation": {"old": False, "new": True}}
    assert scene.memory.links == {}


async def test_an_update_without_changes_still_lists_the_scripts(scene: PackageScene) -> None:
    builder, _, created = await _bound_skill(scene, skill_package())
    response = await _patch(builder, created, require_confirmation=False)
    assert response.json() == created
    assert scene.successes(UPDATE) == []


async def test_new_scripts_are_there_right_after_an_upgrade(scene: PackageScene) -> None:
    """不用改绑定：新版本加的脚本直接就在，去掉的不再列出来。"""
    old = skill_package("1.0.0")
    new = skill_package("1.1.0", scripts=[script(), script("cut_video")])
    scene.publish(old, new)
    builder, tool, created = await _bound_skill(scene, old)

    assert (await scene.upgrade(tool.id, new)).status_code == HTTPStatus.OK

    (out,) = await _listed(builder)
    assert [(op["operation"], op["available"]) for op in out["operations"]] == [
        ("check_video", True),
        ("cut_video", True),
    ]
    assert out["etag"] == created["etag"]


@pytest.mark.parametrize(
    ("status", "code"),
    [(ToolStatus.DISABLED, "TOOL_DISABLED"), (ToolStatus.REVOKED, "TOOL_REVOKED")],
)
async def test_scripts_of_an_unusable_skill_say_why(
    scene: PackageScene, status: ToolStatus, code: str
) -> None:
    builder, tool, _ = await _bound_skill(scene, skill_package())
    tool.status = status.value

    (out,) = await _listed(builder)
    refused = await _bind(builder, tool, alias="again")

    reasons = [(op["available"], op["unavailable_code"]) for op in out["operations"]]
    assert reasons == [(False, code)] * 2
    assert (refused.status_code, refused.json()["code"]) == (409, "TOOL_DISABLED")


async def test_deleting_a_skill_binding(scene: PackageScene) -> None:
    builder, _, created = await _bound_skill(scene, skill_package())
    response = await builder.client.delete(builder.url(f"/{created['id']}"))
    assert response.status_code == HTTPStatus.NO_CONTENT
    assert scene.memory.bindings == {}
    (audit,) = scene.successes(DELETE)
    assert audit.summary["operations"] == []


# ---------------------------------------------------------------- 函数包


async def test_a_function_package_still_chooses_operations(scene: PackageScene) -> None:
    package = function_package(operations=[operation(), operation("split_text", side_effect=True)])
    tool = scene.seed(package).tool
    builder = await builder_of(scene.harness, tool)

    empty = await _bind(builder, tool)
    response = await _bind(builder, tool, enabled_operations=["split_text"], alias="text")

    assert (empty.status_code, empty.json()["code"]) == (400, "TOOL_OPERATIONS_REQUIRED")
    assert response.status_code == HTTPStatus.CREATED, response.text
    out = response.json()
    (item,) = out["operations"]
    assert (item["operation"], item["function_name"]) == ("split_text", "text__split_text")
    assert item["requires_confirmation"] is True
    assert scene.memory.binding_links(out["id"]) == {"split_text": "text__split_text"}
    cleared = await _patch(builder, out, enabled_operations=[])
    assert (cleared.status_code, cleared.json()["code"]) == (400, "TOOL_OPERATIONS_REQUIRED")
    assert scene.failures() == [
        (CREATE, "TOOL_OPERATIONS_REQUIRED"),
        (UPDATE, "TOOL_OPERATIONS_REQUIRED"),
    ]


async def test_an_operation_the_new_version_dropped_is_reported(scene: PackageScene) -> None:
    """绑定还留着它，照现有规则报问题；MCP 同步里服务去掉的操作也是这样。"""
    old = function_package("1.0.0", operations=[operation(), operation("split_text")])
    new = function_package("1.1.0")
    scene.publish(old, new)
    tool = scene.seed(old).tool
    builder = await builder_of(scene.harness, tool)
    await _bind(builder, tool, enabled_operations=["count_words", "split_text"])

    assert (await scene.upgrade(tool.id, new)).status_code == HTTPStatus.OK

    (out,) = await _listed(builder)
    codes = {op["operation"]: op["unavailable_code"] for op in out["operations"]}
    assert codes == {"count_words": None, "split_text": "TOOL_OPERATION_REMOVED"}


# ---------------------------------------------------------------- 绑定上的配置


def _secrets(scene: PackageScene, binding_id: str) -> dict[str, str]:
    token = scene.memory.bindings[binding_id].secret_enc
    if token is None:
        return {}
    plain = decrypt_secret(CIPHER, SecretColumn.BINDING_CREDENTIAL, binding_id, token)
    return function_secret_values(plain)


@pytest.mark.parametrize(
    ("make", "chosen"),
    [(function_package, ["count_words"]), (skill_package, [])],
    ids=["function", "skill"],
)
async def test_values_on_a_binding_follow_the_manifest(
    scene: PackageScene, make: Callable[..., SamplePackage], chosen: list[str]
) -> None:
    tool = scene.seed(make(config=config_schema()), credential_mode=PER_BINDING).tool
    builder = await builder_of(scene.harness, tool)
    override = {"config": {"region": "us", "limit": 3.0}, "secrets": {"api_key": SECRET_VALUE}}

    response = await _bind(builder, tool, enabled_operations=chosen, config_override=override)

    assert response.status_code == HTTPStatus.CREATED, response.text
    out = response.json()
    assert out["function_config"] == {
        "config_schema": config_schema(),
        "config": {"region": "us", "limit": 3},
        "secret_hints": {"api_key": mask_secret(SECRET_VALUE)},
        "missing": [],
    }
    assert out["credential"] == {"configured": False, "hint": None}
    assert all(op["available"] for op in out["operations"])
    assert SECRET_VALUE not in response.text
    assert _secrets(scene, out["id"]) == {"api_key": SECRET_VALUE}

    change = {"config": {}, "secrets": {"api_key": None}}
    changed = (await _patch(builder, out, config_override=change)).json()

    assert changed["function_config"]["missing"] == ["api_key"]
    codes = {op["unavailable_code"] for op in changed["operations"]}
    assert codes == {"PACKAGE_CONFIG_MISSING"}
    assert (scene.memory.bindings[out["id"]].config_override, _secrets(scene, out["id"])) == (
        {},
        {},
    )
    assert await _listed(builder) == [changed]


@pytest.mark.parametrize(
    ("mode", "override", "code"),
    [
        (PER_BINDING, {"config": {"unknown": 1}}, "FUNCTION_CONFIG_INVALID"),
        (PER_BINDING, {"secrets": {"api_key": "short"}}, "SECRET_TOO_SHORT"),
        (PER_BINDING, {"credential": {"token": SECRET_VALUE}}, "CREDENTIAL_KIND_MISMATCH"),
        (SHARED, {"config": {"region": "us"}}, "CREDENTIAL_MODE_MISMATCH"),
    ],
)
async def test_values_that_do_not_fit_are_refused(
    scene: PackageScene, mode: str, override: dict[str, Any], code: str
) -> None:
    tool = scene.seed(skill_package(config=config_schema()), credential_mode=mode).tool
    builder = await builder_of(scene.harness, tool)
    response = await _bind(builder, tool, config_override=override)
    assert (response.status_code, response.json()["code"]) == (400, code)
    assert scene.memory.bindings == {}
    assert scene.failures() == [(CREATE, code)]


async def test_each_binding_shows_the_schema_of_its_own_tool(scene: PackageScene) -> None:
    """一个智能体里混着几种工具：包的取清单，后台编写的取当前版本，MCP 工具没有。"""
    plain = scene.seed(skill_package(), credential_mode=PER_BINDING).tool
    package = scene.seed(function_package(config=config_schema()), credential_mode=PER_BINDING).tool
    authored, *rows = published(config_schema=secret_config_schema(), credential_mode=PER_BINDING)
    scene.memory.add_function(authored, *rows)
    mcp, _ = seed_tool(scene.harness)
    builder = await builder_of(scene.harness, plain)
    chosen = {plain.id: [], package.id: ["count_words"], authored.id: ["run"], mcp.id: ["search"]}
    for tool in (plain, package, authored, mcp):
        await scene.harness.grant_tool_use(builder.logged.user, tool)
        response = await _bind(builder, tool, enabled_operations=chosen[tool.id])
        assert response.status_code == HTTPStatus.CREATED, response.text

    configs = {item["tool"]["id"]: item["function_config"] for item in await _listed(builder)}

    assert configs.pop(mcp.id) is None
    assert {tool_id: config["config_schema"] for tool_id, config in configs.items()} == {
        plain.id: {},
        package.id: config_schema(),
        authored.id: secret_config_schema(),
    }
