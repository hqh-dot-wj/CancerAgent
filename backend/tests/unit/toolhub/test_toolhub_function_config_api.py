"""函数工具工具级的配置（不连数据库，docs/design/executor-v1.md 10.4、10.8）。

- PUT /tools/{id}/function/config 带工具的 If-Match；按当前版本的 config_schema 校验，还没发布时按
  草稿的；
- config 整份替换；secrets 给值的改、给 null 的清、没给的不动；全部清空时 secret_enc 为空；
- 响应是 ToolOut：function.config 里是脱敏提示和还缺的必填项，不带明文；
- per_binding 的工具 400 CREDENTIAL_MODE_MISMATCH；不合 schema 400 FUNCTION_CONFIG_INVALID，密钥
  太短 400 SECRET_TOO_SHORT；
- 审计 toolhub.function.config 摘要只有配置项名；outbox toolhub.tool.changed；没有变化时什么都不写；
- 存着的密钥解不开时照样能重新填：当作没有旧值，只留这次填的；不碰密钥的修改不受影响。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.toolhub.admin.tools_views import tool_etag
from app.toolhub.enums import CredentialMode
from app.toolhub.execution.secrets import (
    SecretColumn,
    decrypt_secret,
    encrypt_secret,
    function_secret_hints,
    function_secret_values,
    mask_secret,
)
from app.toolhub.tables import InstalledToolTable
from tests.helpers.iam_app import LoggedIn
from tests.helpers.toolhub_admin_app import API, CIPHER, ToolhubAdminApp, build_toolhub_admin_app
from tests.helpers.toolhub_admin_seed import make_tool
from tests.helpers.toolhub_function_support import (
    LOST_CIPHER,
    OTHER_SECRET_VALUE,
    SECRET_VALUE,
    FakeFunctionExecutor,
    function_draft,
    function_tool,
    published,
    sealed,
    secret_config_schema,
)

pytestmark = pytest.mark.unit

MANAGE = ("tool.read", "tool.manage")


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[ToolhubAdminApp]:
    async with build_toolhub_admin_app(test_settings) as built:
        built.app.state.toolhub_functions = FakeFunctionExecutor()
        yield built


async def _admin(harness: ToolhubAdminApp) -> LoggedIn:
    return await harness.iam.login_as("admin", permissions=MANAGE)


def _seed(harness: ToolhubAdminApp, **tool_fields: Any) -> str:
    tool = function_tool(**tool_fields)
    harness.memory.add_function(tool, function_draft(tool, config_schema=secret_config_schema()))
    return tool.id


async def _put(harness: ToolhubAdminApp, admin: LoggedIn, tool_id: str, **body: Any) -> Any:
    etag = tool_etag(harness.memory.tools[tool_id])
    url = f"{API}/tools/{tool_id}/function/config"
    return await admin.client.put(url, json=body, headers={"If-Match": etag})


def _stored_secrets(harness: ToolhubAdminApp, tool_id: str) -> dict[str, str] | None:
    token = harness.memory.tools[tool_id].secret_enc
    if token is None:
        return None
    plain = decrypt_secret(CIPHER, SecretColumn.TOOL_CREDENTIAL, tool_id, token)
    return function_secret_values(plain)


async def test_config_and_secrets_are_saved(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    body = {"config": {"region": "us", "limit": 3.0}, "secrets": {"api_key": SECRET_VALUE}}
    response = await _put(harness, admin, tool_id, **body)
    assert response.status_code == HTTPStatus.OK, response.text
    out = response.json()
    assert response.headers["ETag"] == out["etag"]
    config = out["function"]["config"]
    assert config["config"] == {"region": "us", "limit": 3}
    assert config["secret_hints"] == {"api_key": mask_secret(SECRET_VALUE)}
    assert config["missing"] == []
    assert SECRET_VALUE not in response.text
    tool = harness.memory.tools[tool_id]
    assert (tool.config, tool.version) == ({"region": "us", "limit": 3}, 2)
    assert _stored_secrets(harness, tool_id) == {"api_key": SECRET_VALUE}
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.function.config"
    assert audit.summary == {
        "config": ["limit", "region"],
        "secrets_set": ["api_key"],
        "secrets_cleared": [],
    }
    assert SECRET_VALUE not in str(audit.summary)
    assert harness.memory.topics() == ["toolhub.tool.changed"]


async def test_secrets_are_kept_replaced_and_cleared(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    await _put(harness, admin, tool_id, secrets={"api_key": SECRET_VALUE})
    # 没给的不动；config 整份替换
    kept = await _put(harness, admin, tool_id, config={"region": "eu"})
    assert kept.status_code == HTTPStatus.OK
    assert _stored_secrets(harness, tool_id) == {"api_key": SECRET_VALUE}
    replaced = await _put(harness, admin, tool_id, secrets={"api_key": OTHER_SECRET_VALUE})
    assert replaced.json()["function"]["config"]["config"] == {}
    assert _stored_secrets(harness, tool_id) == {"api_key": OTHER_SECRET_VALUE}
    cleared = await _put(harness, admin, tool_id, secrets={"api_key": None})
    assert cleared.status_code == HTTPStatus.OK
    tool = harness.memory.tools[tool_id]
    assert (tool.secret_enc, tool.secret_hints) == (None, {})
    assert cleared.json()["function"]["config"]["missing"] == ["api_key"]
    actions = [row.summary["secrets_cleared"] for row in harness.audit.rows]
    assert actions[-1] == ["api_key"]


async def test_no_change_writes_nothing(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness, config={"region": "us"})
    response = await _put(harness, admin, tool_id, config={"region": "us"})
    assert response.status_code == HTTPStatus.OK
    assert harness.memory.tools[tool_id].version == 1
    assert harness.audit.rows == []
    assert harness.memory.events == []


async def test_published_tools_follow_the_current_version(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool, draft, version, operation = published(config_schema=secret_config_schema())
    draft.config_schema = {"type": "object", "properties": {"draft_only": {"type": "string"}}}
    harness.memory.add_function(tool, draft, version, operation)
    response = await _put(harness, admin, tool.id, config={"draft_only": "x"})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert [issue["path"] for issue in response.json()["issues"]] == ["/config/draft_only"]
    ok = await _put(harness, admin, tool.id, config={"region": "us"})
    assert ok.json()["function"]["config"]["config_schema"] == version.config_schema


async def test_invalid_values(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    bad = await _put(harness, admin, tool_id, config={"limit": "ten"}, secrets={"region": None})
    assert bad.status_code == HTTPStatus.BAD_REQUEST
    problem = bad.json()
    assert problem["code"] == "FUNCTION_CONFIG_INVALID"
    assert [issue["path"] for issue in problem["issues"]] == ["/config/limit", "/secrets/region"]
    short = await _put(harness, admin, tool_id, secrets={"api_key": "short"})
    assert short.status_code == HTTPStatus.BAD_REQUEST
    assert short.json()["code"] == "SECRET_TOO_SHORT"
    assert [row.error_code for row in harness.audit.detached_rows] == [
        "FUNCTION_CONFIG_INVALID",
        "SECRET_TOO_SHORT",
    ]
    assert harness.memory.tools[tool_id].secret_enc is None


async def test_per_binding_tools_have_no_tool_level_config(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness, credential_mode=CredentialMode.PER_BINDING.value)
    response = await _put(harness, admin, tool_id, config={"region": "us"})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "CREDENTIAL_MODE_MISMATCH"


async def test_config_needs_the_tool_etag(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool_id = _seed(harness)
    url = f"{API}/tools/{tool_id}/function/config"
    missing = await admin.client.put(url, json={})
    assert missing.status_code == HTTPStatus.PRECONDITION_REQUIRED
    draft = (await admin.client.get(f"{API}/tools/{tool_id}/function")).json()["etag"]
    stale = await admin.client.put(url, json={}, headers={"If-Match": draft})
    assert stale.status_code == HTTPStatus.PRECONDITION_FAILED


async def test_config_of_mcp_tools_is_type_mismatch(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool = make_tool()
    harness.memory.add_tool(tool)
    url = f"{API}/tools/{tool.id}/function/config"
    response = await admin.client.put(url, json={}, headers={"If-Match": tool_etag(tool)})
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "TOOL_TYPE_MISMATCH"


# ---------------------------------------------------------------- 存着的密钥解不开

UNREADABLE = "toolhub.config.secret_unreadable"
OLD = {"api_key": SECRET_VALUE, "token": SECRET_VALUE}  # token 是以前的版本留下的


def _lost_key(tool_id: str) -> str:
    """平台的密钥环里没有加密时用的那一版主密钥。"""
    return sealed(LOST_CIPHER, SecretColumn.TOOL_CREDENTIAL, tool_id, OLD)[0]


def _another_row(_: str) -> str:
    return sealed(CIPHER, SecretColumn.TOOL_CREDENTIAL, "tol_another", OLD)[0]


def _not_an_object(tool_id: str) -> str:
    """解得开，但不是一组配置项：解析的异常里带着明文。"""
    return encrypt_secret(CIPHER, SecretColumn.TOOL_CREDENTIAL, tool_id, SECRET_VALUE)


def _seed_unreadable(harness: ToolhubAdminApp, make: Any = _lost_key) -> InstalledToolTable:
    tool = harness.memory.tools[_seed(harness, config={"region": "us"})]
    tool.secret_enc, tool.secret_hints = make(tool.id), function_secret_hints(OLD)
    return tool


def _leaked(harness: ToolhubAdminApp, caplog: pytest.LogCaptureFixture, *values: str) -> bool:
    """日志（连同附带的字段、异常）和审计里有没有不该出现的内容。"""
    text = caplog.text + str([vars(record) for record in caplog.records])
    text += str([row.summary for row in harness.audit.rows])
    return any(value in text for value in values)


@pytest.mark.parametrize("make", [_lost_key, _another_row, _not_an_object])
async def test_unreadable_secrets_can_be_filled_in_again(
    harness: ToolhubAdminApp, caplog: pytest.LogCaptureFixture, make: Any
) -> None:
    """别的旧项的值也没有了，提示跟着去掉，不能看着像还填着。"""
    admin = await _admin(harness)
    tool = _seed_unreadable(harness, make)
    before = str(tool.secret_enc)

    response = await _put(harness, admin, tool.id, secrets={"api_key": OTHER_SECRET_VALUE})

    assert response.status_code == HTTPStatus.OK, response.text
    config = response.json()["function"]["config"]
    assert config["secret_hints"] == {"api_key": mask_secret(OTHER_SECRET_VALUE)}
    assert config["missing"] == []
    assert _stored_secrets(harness, tool.id) == {"api_key": OTHER_SECRET_VALUE}
    (audit,) = harness.audit.rows
    assert (audit.summary["secrets_set"], audit.summary["secrets_cleared"]) == (
        ["api_key"],
        ["token"],
    )
    assert f"{UNREADABLE}: installed_tool_secret {tool.id}" in caplog.messages
    assert not _leaked(harness, caplog, before, str(tool.secret_enc), *OLD.values())


async def test_unreadable_secrets_can_be_cleared(harness: ToolhubAdminApp) -> None:
    admin = await _admin(harness)
    tool = _seed_unreadable(harness)

    response = await _put(harness, admin, tool.id, secrets={"api_key": None})

    assert response.status_code == HTTPStatus.OK, response.text
    assert (tool.secret_enc, tool.secret_hints) == (None, {})
    assert response.json()["function"]["config"]["missing"] == ["api_key"]
    (audit,) = harness.audit.rows
    assert audit.summary["secrets_cleared"] == ["api_key", "token"]


@pytest.mark.parametrize("secrets", [{}, {"never_set": None}])
async def test_unreadable_secrets_stay_when_nothing_is_filled_in(
    harness: ToolhubAdminApp, secrets: dict[str, None]
) -> None:
    """可能只是主密钥没配全：没有动到密钥的修改照样能存，密文留着。"""
    admin = await _admin(harness)
    tool = _seed_unreadable(harness)
    before = (tool.secret_enc, dict(tool.secret_hints))

    response = await _put(harness, admin, tool.id, config={"region": "eu"}, secrets=secrets)

    assert response.status_code == HTTPStatus.OK, response.text
    assert tool.config == {"region": "eu"}
    assert (tool.secret_enc, tool.secret_hints) == before
    (audit,) = harness.audit.rows
    assert (audit.summary["secrets_set"], audit.summary["secrets_cleared"]) == ([], [])
