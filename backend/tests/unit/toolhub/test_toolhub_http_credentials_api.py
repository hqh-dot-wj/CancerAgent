"""HTTP 凭据与目标检查（不连数据库，docs/design/toolhub-v1.md 第 2.4、6、8.5、9.2 节）。

- 新建：201，响应头 ETag；只写不读，密文按 http_credential:{id} 加密，响应只有 hint；
  header 类的请求头名按 5.4 的规则查（400 HEADER_NOT_ALLOWED）；同一个智能体里重名 409；
- 列表按名称排，只列这个智能体的；
- 修改：If-Match；更换的密钥要和 kind 一致（400 CREDENTIAL_KIND_MISMATCH）；改名、改目标源；
  没有变化不加 version；
- 删除：线上版本还引用时 409 CREDENTIAL_IN_USE（带 references）；
- 目标检查：url 截到第一个占位符之前交给 ToolhubService；认不出的问题码按地址不允许处理。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.iam.permissions import Level
from tests.helpers.toolhub_admin_app import (
    API,
    ToolhubAdminApp,
    build_toolhub_admin_app,
    reference,
)
from tests.helpers.toolhub_bindings_support import Builder, builder_of

pytestmark = pytest.mark.unit

TOKEN = "tok-live-0123456789"
ORIGIN = "https://api.example.com:443"
CHANGED_TOPIC = "toolhub.http_credential.changed"


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[ToolhubAdminApp]:
    async with build_toolhub_admin_app(test_settings) as built:
        yield built


def _url(builder: Builder, suffix: str = "") -> str:
    return f"{API}/agents/{builder.agent_id}/http-credentials{suffix}"


def _bearer(name: str = "订单系统", **overrides: Any) -> dict[str, Any]:
    body = {"name": name, "kind": "bearer", "allowed_origin": "https://API.example.com"}
    return body | {"secret": {"token": TOKEN}} | overrides


async def _created(
    harness: ToolhubAdminApp, body: dict[str, Any] | None = None
) -> tuple[Builder, dict[str, Any]]:
    builder = await builder_of(harness)
    response = await builder.client.post(_url(builder), json=body or _bearer())
    assert response.status_code == HTTPStatus.CREATED, response.text
    harness.audit.rows.clear()
    harness.memory.events.clear()
    return builder, response.json()


# ---------------------------------------------------------------- 新建与列表


async def test_create_bearer_credential(harness: ToolhubAdminApp) -> None:
    builder = await builder_of(harness)
    response = await builder.client.post(_url(builder), json=_bearer())
    assert response.status_code == HTTPStatus.CREATED
    out = response.json()
    assert response.headers["ETag"] == out["etag"]
    assert out["allowed_origin"] == ORIGIN
    assert out["hint"] == "Bearer tok-l...789"
    assert out["header_name"] is None
    assert TOKEN not in response.text
    assert harness.credential_secret(out["id"]) == TOKEN
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.http_credential.create"
    assert (audit.resource_type, audit.resource_id) == ("agent", str(builder.agent_id))
    assert TOKEN not in json.dumps(dict(audit.summary))
    assert harness.memory.events == [
        (
            CHANGED_TOPIC,
            {"credential_id": out["id"], "agent_id": str(builder.agent_id), "deleted": False},
        )
    ]


async def test_create_basic_and_header_credentials(harness: ToolhubAdminApp) -> None:
    builder = await builder_of(harness)
    basic = _bearer(
        "基础认证", kind="basic", secret={"username": "robot", "password": "pa55word-xyz"}
    )
    out = (await builder.client.post(_url(builder), json=basic)).json()
    assert out["hint"] == "Basic ro***:pa55w...xyz"
    assert json.loads(harness.credential_secret(out["id"])) == {
        "username": "robot",
        "password": "pa55word-xyz",
    }
    header = _bearer("请求头", kind="header", header_name="X-Api-Key", secret={"value": TOKEN})
    out = (await builder.client.post(_url(builder), json=header)).json()
    assert (out["header_name"], out["hint"]) == ("X-Api-Key", "X-Api-Key: tok-l...789")


@pytest.mark.parametrize("name", ["Host", "Proxy-Authorization", "Bad Header", "Transfer-Encoding"])
async def test_header_names_are_checked(harness: ToolhubAdminApp, name: str) -> None:
    builder = await builder_of(harness)
    body = _bearer(kind="header", header_name=name, secret={"value": TOKEN})
    response = await builder.client.post(_url(builder), json=body)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "HEADER_NOT_ALLOWED"
    assert harness.memory.credentials == {}


async def test_names_are_unique_per_agent(harness: ToolhubAdminApp) -> None:
    builder, _ = await _created(harness)
    response = await builder.client.post(_url(builder), json=_bearer())
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "HTTP_CREDENTIAL_NAME_DUPLICATE"
    (failure,) = harness.audit.detached_rows
    assert failure.action == "toolhub.http_credential.create"
    other = await builder_of(harness, username="other")
    assert (await other.client.post(_url(other), json=_bearer())).status_code == HTTPStatus.CREATED


async def test_list_is_sorted_and_per_agent(harness: ToolhubAdminApp) -> None:
    builder, _ = await _created(harness, _bearer("b-凭据"))
    await builder.client.post(_url(builder), json=_bearer("a-凭据"))
    other = await builder_of(harness, username="other")
    await other.client.post(_url(other), json=_bearer("别人的"))
    items = (await builder.client.get(_url(builder))).json()
    assert [item["name"] for item in items] == ["a-凭据", "b-凭据"]
    assert all("secret" not in item and "token" not in item for item in items)


async def test_idempotent_create_uses_the_secret(harness: ToolhubAdminApp) -> None:
    builder = await builder_of(harness)
    headers = {"Idempotency-Key": "cred-once"}
    first = await builder.client.post(_url(builder), json=_bearer(), headers=headers)
    again = await builder.client.post(_url(builder), json=_bearer(), headers=headers)
    assert first.json() == again.json()
    assert len(harness.memory.credentials) == 1
    changed = _bearer(secret={"token": "tok-live-other-9876"})
    response = await builder.client.post(_url(builder), json=changed, headers=headers)
    assert response.json()["code"] == "IDEMPOTENCY_KEY_CONFLICT"


# ---------------------------------------------------------------- 修改与删除


async def _patch(builder: Builder, out: dict[str, Any], body: dict[str, Any]) -> Any:
    url = _url(builder, f"/{out['id']}")
    return await builder.client.patch(url, json=body, headers={"If-Match": out["etag"]})


async def test_update_needs_if_match(harness: ToolhubAdminApp) -> None:
    builder, out = await _created(harness)
    url = _url(builder, f"/{out['id']}")
    missing = await builder.client.patch(url, json={"name": "x"})
    assert missing.status_code == HTTPStatus.PRECONDITION_REQUIRED
    stale = await builder.client.patch(url, json={"name": "x"}, headers={"If-Match": '"old"'})
    assert stale.status_code == HTTPStatus.PRECONDITION_FAILED


async def test_replace_the_secret_and_move_the_origin(harness: ToolhubAdminApp) -> None:
    builder, out = await _created(harness)
    body = {
        "secret": {"token": "tok-next-abcdefgh"},
        "allowed_origin": "https://api2.example.com:8443",
    }
    response = await _patch(builder, out, body)
    assert response.status_code == HTTPStatus.OK
    changed = response.json()
    assert response.headers["ETag"] == changed["etag"] != out["etag"]
    assert changed["hint"] == "Bearer tok-n...fgh"
    assert changed["allowed_origin"] == "https://api2.example.com:8443"
    assert harness.credential_secret(out["id"]) == "tok-next-abcdefgh"
    (audit,) = harness.audit.rows
    assert audit.summary["changes"] == {
        "hint": {"old": "Bearer tok-l...789", "new": "Bearer tok-n...fgh"},
        "allowed_origin": {"old": ORIGIN, "new": "https://api2.example.com:8443"},
    }


async def test_moving_the_origin_requires_the_secret(harness: ToolhubAdminApp) -> None:
    """不重填密钥就改目标源，等于不知道密钥也能把它发到别的源：拒绝，密钥和目标源都不变。"""
    builder, out = await _created(harness)
    moved = {"allowed_origin": "https://api2.example.com:8443"}
    response = await _patch(builder, out, moved)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "CREDENTIAL_SECRET_REQUIRED"
    assert harness.credential_secret(out["id"]) == TOKEN
    (failure,) = harness.audit.detached_rows
    assert failure.error_code == "CREDENTIAL_SECRET_REQUIRED"
    same = await _patch(builder, out, {"name": "改名", "allowed_origin": ORIGIN})
    assert same.status_code == HTTPStatus.OK
    assert same.json()["allowed_origin"] == ORIGIN


async def test_secret_must_match_the_kind(harness: ToolhubAdminApp) -> None:
    builder, out = await _created(harness)
    response = await _patch(builder, out, {"secret": {"value": "x-123456789"}})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "CREDENTIAL_KIND_MISMATCH"
    assert harness.credential_secret(out["id"]) == TOKEN
    (failure,) = harness.audit.detached_rows
    assert failure.error_code == "CREDENTIAL_KIND_MISMATCH"


async def test_rename_to_a_taken_name(harness: ToolhubAdminApp) -> None:
    builder, out = await _created(harness)
    await builder.client.post(_url(builder), json=_bearer("另一个"))
    response = await _patch(builder, out, {"name": "另一个"})
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "HTTP_CREDENTIAL_NAME_DUPLICATE"


async def test_kind_and_header_name_cannot_change(harness: ToolhubAdminApp) -> None:
    builder, out = await _created(harness)
    for body in ({"kind": "basic"}, {"header_name": "X-Key"}, {"name": None}):
        response = await _patch(builder, out, body)
        assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, body


async def test_noop_update(harness: ToolhubAdminApp) -> None:
    builder, out = await _created(harness)
    response = await _patch(builder, out, {"name": out["name"], "allowed_origin": ORIGIN})
    assert response.json()["etag"] == out["etag"]
    assert harness.audit.all_rows() == []


async def test_delete_referenced_credential(harness: ToolhubAdminApp) -> None:
    builder, out = await _created(harness)
    harness.references.items = [reference(out["id"], builder.agent_id, kind="http_credential")]
    response = await builder.client.delete(_url(builder, f"/{out['id']}"))
    assert response.status_code == HTTPStatus.CONFLICT
    problem = response.json()
    assert problem["code"] == "CREDENTIAL_IN_USE"
    assert problem["references"][0]["kind"] == "http_credential"
    assert harness.references.queries[-1] == ((), (out["id"],))
    assert out["id"] in harness.memory.credentials


async def test_delete_credential(harness: ToolhubAdminApp) -> None:
    builder, out = await _created(harness)
    response = await builder.client.delete(_url(builder, f"/{out['id']}"))
    assert response.status_code == HTTPStatus.NO_CONTENT
    assert harness.memory.credentials == {}
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.http_credential.delete"
    assert harness.memory.events[-1][1]["deleted"] is True


async def test_viewers_cannot_write(harness: ToolhubAdminApp) -> None:
    owner, out = await _created(harness)
    viewer = await harness.iam.login_as("viewer")
    await harness.grant_agent(viewer.user, owner.agent_id, Level.VIEW)
    assert (await viewer.client.get(_url(owner))).status_code == HTTPStatus.OK
    response = await viewer.client.delete(_url(owner, f"/{out['id']}"))
    assert response.status_code == HTTPStatus.FORBIDDEN
    check = await viewer.client.post(_check_url(owner), json={"url": "https://a.example.com/"})
    assert check.status_code == HTTPStatus.FORBIDDEN


# ---------------------------------------------------------------- 目标检查


def _check_url(builder: Builder) -> str:
    return f"{API}/agents/{builder.agent_id}/http-targets/check"


async def test_target_check_passes_the_template_through(harness: ToolhubAdminApp) -> None:
    """写死的部分由 ToolhubService 截（8.5）：没有占位符时它才知道路径是完整的。"""
    builder = await builder_of(harness)
    url = "https://api.example.com/v1/{{#start.id#}}/items?q={{#x.y#}}"
    body = {"url": url, "credential_id": "hcred_1"}
    response = await builder.client.post(_check_url(builder), json=body)
    assert response.status_code == HTTPStatus.OK
    assert response.json() == {"allowed": True, "code": None}
    assert harness.toolhub.target_checks == [(url, str(builder.agent_id), "hcred_1")]
    assert harness.audit.all_rows() == []


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("HTTP_TARGET_NOT_ALLOWED", "HTTP_TARGET_NOT_ALLOWED"),
        ("CREDENTIAL_ORIGIN_MISMATCH", "CREDENTIAL_ORIGIN_MISMATCH"),
        ("CREDENTIAL_NOT_FOUND", "CREDENTIAL_NOT_FOUND"),
        ("SOMETHING_NEW", "HTTP_TARGET_NOT_ALLOWED"),
    ],
)
async def test_target_check_reports_the_code(
    harness: ToolhubAdminApp, code: str, expected: str
) -> None:
    builder = await builder_of(harness)
    harness.toolhub.http_target_code = code
    response = await builder.client.post(
        _check_url(builder), json={"url": "https://x.example.com/"}
    )
    assert response.json() == {"allowed": False, "code": expected}


async def test_target_check_without_a_service(harness: ToolhubAdminApp) -> None:
    builder = await builder_of(harness)
    del harness.app.state.toolhub_service
    response = await builder.client.post(
        _check_url(builder), json={"url": "https://x.example.com/"}
    )
    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert response.json()["code"] == "TOOLHUB_UNINITIALIZED"
