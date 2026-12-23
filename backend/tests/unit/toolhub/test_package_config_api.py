"""从仓库装的工具的配置（不连数据库，docs/design/store-v1.md 7.3、7.6）。

- PUT /tools/{id}/package/config：配置项取当前版本清单的 config，规则同函数工具的
  （test_toolhub_function_config_api.py），审计 toolhub.package.config 只有配置项名；
- 换版本以后：新版本里没有的、类型对不上的、明文和密钥互换了的都删掉，别的留着；shared 的改工具上
  的，per_binding 的改各绑定上的；
- 存着的密钥解不开：重新填写时当作没有旧值；要删掉其中几项的升级、切换 409，不悄悄丢掉密钥，一项都
  不用删的照常。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from http import HTTPStatus
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.toolhub.admin.tools_views import tool_etag
from app.toolhub.enums import CredentialMode
from app.toolhub.execution.secrets import SecretColumn, decrypt_secret, function_secret_values
from app.toolhub.tables import InstalledToolTable, ToolBindingTable
from tests.helpers.agentpkg import (
    SamplePackage,
    config_schema,
    function_package,
    skill_package,
)
from tests.helpers.toolhub_admin_app import CIPHER
from tests.helpers.toolhub_admin_seed import make_binding, make_tool
from tests.helpers.toolhub_function_support import (
    LOST_CIPHER,
    OTHER_SECRET_VALUE,
    SECRET_VALUE,
    sealed,
)
from tests.helpers.toolhub_package_app import TOOLS, PackageScene, package_scene

pytestmark = pytest.mark.unit

ACTION = "toolhub.package.config"
UPGRADE = "toolhub.package.upgrade"
ACTIVATE = "toolhub.package.activate"
UNREADABLE = "PACKAGE_SECRETS_UNREADABLE"
PER_BINDING = CredentialMode.PER_BINDING.value


@pytest.fixture
async def scene(test_settings: Settings) -> AsyncIterator[PackageScene]:
    async with package_scene(test_settings) as built:
        yield built


async def _put(scene: PackageScene, tool: InstalledToolTable, **body: Any) -> httpx.Response:
    headers = {"If-Match": tool_etag(tool)}
    url = f"{TOOLS}/{tool.id}/package/config"
    return await scene.admin.client.put(url, json=body, headers=headers)


def _secrets(row: InstalledToolTable | ToolBindingTable) -> dict[str, str]:
    """解开存着的密钥；没有时是空的。"""
    if row.secret_enc is None:
        return {}
    is_tool = isinstance(row, InstalledToolTable)
    column = SecretColumn.TOOL_CREDENTIAL if is_tool else SecretColumn.BINDING_CREDENTIAL
    return function_secret_values(decrypt_secret(CIPHER, column, row.id, row.secret_enc))


# ---------------------------------------------------------------- 填配置


@pytest.mark.parametrize("make", [function_package, skill_package])
async def test_config_and_secrets_are_saved(
    scene: PackageScene, make: Callable[..., SamplePackage]
) -> None:
    tool = scene.seed(make(config=config_schema())).tool

    response = await _put(
        scene, tool, config={"region": "us", "limit": 3.0}, secrets={"api_key": SECRET_VALUE}
    )

    assert response.status_code == HTTPStatus.OK, response.text
    out = response.json()
    assert response.headers["ETag"] == out["etag"]
    config = out["package"]["config"]
    assert config["config_schema"] == config_schema()
    assert (config["config"], config["missing"]) == ({"region": "us", "limit": 3}, [])
    assert list(config["secret_hints"]) == ["api_key"]
    assert SECRET_VALUE not in response.text
    assert _secrets(tool) == {"api_key": SECRET_VALUE}
    (audit,) = scene.harness.audit.rows
    assert (audit.action, audit.resource_id) == (ACTION, tool.id)
    assert audit.summary == {
        "config": ["limit", "region"],
        "secrets_set": ["api_key"],
        "secrets_cleared": [],
    }
    assert scene.memory.topics() == ["toolhub.tool.changed"]


async def test_the_etag_must_match(scene: PackageScene) -> None:
    tool = scene.seed(function_package(config=config_schema())).tool
    url = f"{TOOLS}/{tool.id}/package/config"
    client = scene.admin.client
    missing = await client.put(url, json={"config": {}})
    stale = await client.put(url, json={"config": {}}, headers={"If-Match": '"stale"'})
    assert [missing.status_code, stale.status_code] == [
        HTTPStatus.PRECONDITION_REQUIRED,
        HTTPStatus.PRECONDITION_FAILED,
    ]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"config": {"unknown": 1}}, "FUNCTION_CONFIG_INVALID"),
        ({"config": {"limit": "三"}}, "FUNCTION_CONFIG_INVALID"),
        ({"secrets": {"api_key": "short"}}, "SECRET_TOO_SHORT"),
    ],
)
async def test_values_are_checked_against_the_manifest(
    scene: PackageScene, body: dict[str, Any], code: str
) -> None:
    tool = scene.seed(function_package(config=config_schema())).tool
    response = await _put(scene, tool, **body)
    assert (response.status_code, response.json()["code"]) == (400, code)
    assert (tool.config, tool.secret_enc, tool.version) == ({}, None, 1)
    assert scene.failures() == [(ACTION, code)]


async def test_per_binding_tools_are_configured_on_their_bindings(scene: PackageScene) -> None:
    tool = scene.seed(function_package(config=config_schema()), credential_mode=PER_BINDING).tool
    response = await _put(scene, tool, config={"region": "us"})
    assert (response.status_code, response.json()["code"]) == (400, "CREDENTIAL_MODE_MISMATCH")


async def test_other_tools_are_refused(scene: PackageScene) -> None:
    manual = make_tool()
    scene.memory.add_tool(manual)
    response = await _put(scene, manual, config={})
    assert (response.status_code, response.json()["code"]) == (409, "TOOL_TYPE_MISMATCH")


# ---------------------------------------------------------------- 换版本以后


def _versions() -> tuple[SamplePackage, SamplePackage]:
    """新版本：region 换成密钥，limit 换成字符串，token 去掉，api_key 不变，多一个必填的 team。"""
    string, secret = {"type": "string"}, {"type": "string", "x-secret": True}
    old = config_schema(
        api_key=secret, token=secret, region=string, limit={"type": "integer"}, title=string
    )
    new = config_schema(api_key=secret, region=secret, limit=string, title=string, team=string) | {
        "required": ["api_key", "team"]
    }
    return function_package("1.0.0", config=old), function_package("1.1.0", config=new)


CONFIG = {"region": "cn", "limit": 3, "title": "日报"}
SECRETS = {"api_key": SECRET_VALUE, "token": OTHER_SECRET_VALUE}


async def test_values_the_new_version_cannot_use_are_dropped(scene: PackageScene) -> None:
    old, new = _versions()
    scene.publish(old, new)
    tool = scene.seed(old).tool
    assert (await _put(scene, tool, config=CONFIG, secrets=SECRETS)).status_code == HTTPStatus.OK

    out = (await scene.upgrade(tool.id, new)).json()

    assert tool.config == {"title": "日报"}
    assert _secrets(tool) == {"api_key": SECRET_VALUE}
    assert tool.required_config == ["api_key", "team"]
    config = out["package"]["config"]
    assert (config["config"], config["missing"]) == ({"title": "日报"}, ["team"])
    (audit,) = scene.successes(UPGRADE)
    assert audit.summary["cleared_tool_config"] == ["limit", "region", "token"]
    assert "cleared_binding_config" not in audit.summary


async def test_values_still_in_use_are_left_alone(scene: PackageScene) -> None:
    """配置项没变时不重新加密，审计里也不提。"""
    old, new = (function_package(item, config=config_schema()) for item in ("1.0.0", "1.1.0"))
    scene.publish(old, new)
    tool = scene.seed(old).tool
    await _put(scene, tool, config={"limit": 3}, secrets={"api_key": SECRET_VALUE})
    before = tool.secret_enc

    await scene.upgrade(tool.id, new)

    assert (tool.config, tool.secret_enc) == ({"limit": 3}, before)
    (audit,) = scene.successes(UPGRADE)
    assert "cleared_tool_config" not in audit.summary


async def test_values_on_the_bindings_are_dropped_too(scene: PackageScene) -> None:
    """只动用不上的那几个绑定，版本号跟着加，正开着的编辑弹窗会发现已经变了。"""
    old, new = _versions()
    scene.publish(old, new)
    tool = scene.seed(old, credential_mode=PER_BINDING).tool
    agent_id = uuid.uuid4()
    stale, fine, empty = (make_binding(tool, agent_id, alias) for alias in ("a", "b", "c"))
    for binding, values in ((stale, SECRETS), (fine, {"api_key": SECRET_VALUE})):
        binding.secret_enc, binding.secret_hints = sealed(
            CIPHER, SecretColumn.BINDING_CREDENTIAL, binding.id, values
        )
    stale.config_override = dict(CONFIG)
    fine.config_override = {"title": "周报"}
    for binding in (stale, fine, empty):
        scene.memory.add_binding(binding)

    assert (await scene.upgrade(tool.id, new)).status_code == HTTPStatus.OK

    assert (stale.config_override, _secrets(stale)) == (
        {"title": "日报"},
        {"api_key": SECRET_VALUE},
    )
    assert (fine.config_override, _secrets(fine)) == (
        {"title": "周报"},
        {"api_key": SECRET_VALUE},
    )
    assert [binding.version for binding in (stale, fine, empty)] == [2, 1, 1]
    (audit,) = scene.successes(UPGRADE)
    assert audit.summary["cleared_binding_config"] == 1
    assert "cleared_tool_config" not in audit.summary


# ---------------------------------------------------------------- 存着的密钥解不开


def _lose_key(
    row: InstalledToolTable | ToolBindingTable, column: SecretColumn, values: dict[str, str]
) -> str:
    """换成平台解不开的密文，返回它。"""
    row.secret_enc, row.secret_hints = sealed(LOST_CIPHER, column, row.id, values)
    return row.secret_enc


def _refusal(response: httpx.Response) -> tuple[int, str, str, str | None]:
    body = response.json()
    return response.status_code, body["code"], body["title"], body.get("detail")


@pytest.mark.parametrize("change", ["upgrade", "activate"])
async def test_secrets_that_cannot_be_opened_are_not_dropped_silently(
    scene: PackageScene, caplog: pytest.LogCaptureFixture, change: str
) -> None:
    """可能只是主密钥没配全：不换版本、不动密文，重新填写以后再换。"""
    old, new = _versions()
    scene.publish(old, new)
    tool = scene.seed(old).tool
    if change == "activate":
        scene.keep(tool, new)
    before = _lose_key(tool, SecretColumn.TOOL_CREDENTIAL, SECRETS)
    call = getattr(scene, change)

    refused = await call(tool.id, new)

    assert _refusal(refused) == (409, UNREADABLE, "密钥配置无法解密，请先重新填写", None)
    assert (tool.secret_enc, sorted(tool.secret_hints)) == (before, ["api_key", "token"])
    action = UPGRADE if change == "upgrade" else ACTIVATE
    assert scene.failures() == [(action, UNREADABLE)]
    logged = caplog.text + str([vars(record) for record in caplog.records])
    summaries = [row.summary for row in scene.harness.audit.detached_rows]
    assert before not in logged + str(summaries)


async def test_a_refused_upgrade_changes_nothing_and_works_after_filling_in(
    scene: PackageScene,
) -> None:
    old, new = _versions()
    scene.publish(old, new)
    tool = scene.seed(old).tool
    _lose_key(tool, SecretColumn.TOOL_CREDENTIAL, SECRETS)

    assert (await scene.upgrade(tool.id, new)).status_code == HTTPStatus.CONFLICT
    assert (tool.package_version, scene.versions(tool.id)) == ("1.0.0", {"1.0.0": "current"})
    assert len(scene.ports.archives.objects) == 1

    filled = await _put(scene, tool, secrets={"api_key": SECRET_VALUE})
    assert filled.status_code == HTTPStatus.OK, filled.text
    assert _secrets(tool) == {"api_key": SECRET_VALUE}
    assert (await scene.upgrade(tool.id, new)).status_code == HTTPStatus.OK
    assert (tool.package_version, _secrets(tool)) == ("1.1.0", {"api_key": SECRET_VALUE})


async def test_unreadable_secrets_do_not_matter_when_none_is_dropped(scene: PackageScene) -> None:
    """新版本要的密钥项和原来一样：不用解开，密文原样留着，主密钥配回来就能用。"""
    old, new = (function_package(item, config=config_schema()) for item in ("1.0.0", "1.1.0"))
    scene.publish(old, new)
    tool = scene.seed(old).tool
    before = _lose_key(tool, SecretColumn.TOOL_CREDENTIAL, {"api_key": SECRET_VALUE})

    assert (await scene.upgrade(tool.id, new)).status_code == HTTPStatus.OK

    assert (tool.package_version, tool.secret_enc) == ("1.1.0", before)


async def test_the_binding_with_unreadable_secrets_is_named(scene: PackageScene) -> None:
    old, new = _versions()
    scene.publish(old, new)
    tool = scene.seed(old, credential_mode=PER_BINDING).tool
    binding = make_binding(tool, uuid.uuid4(), "poster")
    before = _lose_key(binding, SecretColumn.BINDING_CREDENTIAL, SECRETS)
    scene.memory.add_binding(binding)

    refused = await scene.upgrade(tool.id, new)

    assert _refusal(refused) == (
        409,
        UNREADABLE,
        "密钥配置无法解密，请先重新填写",
        f"绑定 poster（智能体 {binding.agent_id}）",
    )
    assert (binding.secret_enc, binding.version) == (before, 1)
    assert tool.package_version == "1.0.0"
