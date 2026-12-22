"""出网白名单（不连数据库，docs/design/toolhub-v1.md 第 2.5、5.3、9.2 节）。

- 主机：小写、punycode；*.example.com 后面至少两级，不能接 IP，* 只能在最前面；
- 路径前缀：以 / 开头；非保留字符的百分号编码解开、其余转大写，消掉「.」「..」段；
  拒绝 %2F、%5C、反斜杠、空段、?、#；非 ASCII 字符编码成 UTF-8 的百分号形式；
- 端口不填按协议取 443 或 80，PATCH 显式传 null 改回默认；端口要在 TOOLHUB_ALLOWED_PORTS 里，
  端口没变的修改不查（配置收紧以后还能改备注、启停）；
- 读要 tool.read，写要 tool.manage；If-Match；重复 409、500 条上限 409、不合规 400 并记失败审计。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.core.utils import new_prefixed_id, utcnow
from app.toolhub.admin.egress_service import normalize_path, normalize_rule_host
from app.toolhub.tables import EGRESS_RULES_MAX, EgressRuleTable
from tests.helpers.iam_app import LoggedIn
from tests.helpers.toolhub_admin_app import API, ToolhubAdminApp, build_toolhub_admin_app

pytestmark = pytest.mark.unit

RULES = f"{API}/egress-rules"
MANAGE = ("tool.read", "tool.manage")
CHANGED_TOPIC = "toolhub.egress_rule.changed"
# 下面的用例要用到 80、8443；默认配置只有 443
ALLOWED_PORTS = "443,80,8443"


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[ToolhubAdminApp]:
    settings = test_settings.model_copy(update={"toolhub_allowed_ports": ALLOWED_PORTS})
    async with build_toolhub_admin_app(settings) as built:
        yield built


@pytest.fixture
async def admin(harness: ToolhubAdminApp) -> LoggedIn:
    return await harness.iam.login_as("admin", permissions=MANAGE)


# ---------------------------------------------------------------- 规范化


@pytest.mark.parametrize(
    ("raw", "host"),
    [
        ("API.Example.COM", "api.example.com"),
        ("api.example.com.", "api.example.com"),
        ("*.Example.com", "*.example.com"),
        ("*.例子.测试", "*.xn--fsqu00a.xn--0zwm56d"),
        ("10.0.0.5", "10.0.0.5"),
        ("[FD00::1]", "fd00::1"),
    ],
)
def test_rule_hosts(raw: str, host: str) -> None:
    assert normalize_rule_host(raw) == host


@pytest.mark.parametrize(
    "raw", ["*.com", "*.10.0.0.5", "*.[::1]", "a.*.com", "*", "**.a.com", "*example.com", "a b.com"]
)
def test_bad_rule_hosts(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_rule_host(raw)


@pytest.mark.parametrize(
    ("raw", "path"),
    [
        ("/", "/"),
        ("/v1", "/v1"),
        ("/v1/", "/v1/"),
        ("/a/./b/../c", "/a/c"),
        ("/a/b/.", "/a/b/"),
        ("/..", "/"),
        ("/%7euser/%2e%2e/x", "/x"),
        ("/%7Euser", "/~user"),
        ("/a%3ab", "/a%3Ab"),
        ("/搜索", "/%E6%90%9C%E7%B4%A2"),
        ("/a:b@c;d=e", "/a:b@c;d=e"),
        ("/{x}", "/%7Bx%7D"),
    ],
)
def test_paths(raw: str, path: str) -> None:
    assert normalize_path(raw) == path


@pytest.mark.parametrize(
    "raw",
    ["v1", "/a//b", "/a%2Fb", "/a%2fb", "/a%5Cb", "/a\\b", "/a?b", "/a#b", "/a b", "/a%zz", "/a%"],
)
def test_bad_paths(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_path(raw)


# ---------------------------------------------------------------- 接口


def _rule(host: str, **overrides: Any) -> EgressRuleTable:
    now = utcnow()
    values: dict[str, Any] = {
        "id": new_prefixed_id("egr"),
        "scheme": "https",
        "host": host,
        "port": 443,
        "path_prefix": "/",
        "enabled": True,
        "note": None,
        "created_by": "usr_admin",
        "version": 1,
        "created_at": now,
        "updated_at": now,
    }
    return EgressRuleTable(**(values | overrides))


async def test_create_rule(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    body = {"host": "*.Example.com", "path_prefix": "/v1/./api", "note": "  订单  "}
    response = await admin.client.post(RULES, json=body)
    assert response.status_code == HTTPStatus.CREATED
    out = response.json()
    assert response.headers["ETag"] == out["etag"]
    assert (out["scheme"], out["host"], out["port"], out["path_prefix"]) == (
        "https",
        "*.example.com",
        443,
        "/v1/api",
    )
    assert out["created_by"] == admin.user.id
    (audit,) = harness.audit.rows
    assert audit.action == "toolhub.egress_rule.create"
    assert (audit.resource_type, audit.resource_id) == ("egress_rule", out["id"])
    assert harness.memory.events == [(CHANGED_TOPIC, {"rule_id": out["id"]})]


async def test_http_rules_default_to_port_80(admin: LoggedIn) -> None:
    out = (await admin.client.post(RULES, json={"scheme": "http", "host": "10.0.0.5"})).json()
    assert out["port"] == 80


@pytest.mark.parametrize(
    "body",
    [{"host": "*.com"}, {"host": "api.example.com", "path_prefix": "/a//b"}, {"host": "a_b.com"}],
)
async def test_invalid_rules(
    harness: ToolhubAdminApp, admin: LoggedIn, body: dict[str, str]
) -> None:
    response = await admin.client.post(RULES, json=body)
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "EGRESS_RULE_INVALID"
    (failure,) = harness.audit.detached_rows
    assert (failure.action, failure.error_code) == (
        "toolhub.egress_rule.create",
        "EGRESS_RULE_INVALID",
    )


async def test_duplicates_after_normalization(admin: LoggedIn) -> None:
    first = await admin.client.post(RULES, json={"host": "api.example.com", "path_prefix": "/v1"})
    assert first.status_code == HTTPStatus.CREATED
    body = {"host": "API.example.com.", "port": 443, "path_prefix": "/x/../v1"}
    response = await admin.client.post(RULES, json=body)
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "EGRESS_RULE_DUPLICATE"


async def test_rules_are_limited(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    for index in range(EGRESS_RULES_MAX):
        rule = _rule(f"h{index}.example.com")
        harness.memory.rules[rule.id] = rule
    response = await admin.client.post(RULES, json={"host": "one-more.example.com"})
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "EGRESS_RULE_LIMIT"


async def test_list_rules(harness: ToolhubAdminApp) -> None:
    for rule in (_rule("b.example.com"), _rule("a.example.com", port=8443), _rule("a.example.com")):
        harness.memory.rules[rule.id] = rule
    reader = await harness.iam.login_as("reader", permissions=["tool.read"])
    response = await reader.client.get(RULES)
    assert response.status_code == HTTPStatus.OK
    assert [(item["host"], item["port"]) for item in response.json()] == [
        ("a.example.com", 443),
        ("a.example.com", 8443),
        ("b.example.com", 443),
    ]
    denied = await reader.client.post(RULES, json={"host": "x.example.com"})
    assert denied.status_code == HTTPStatus.FORBIDDEN


async def _created(admin: LoggedIn, **body: Any) -> dict[str, Any]:
    response = await admin.client.post(RULES, json={"host": "api.example.com"} | body)
    assert response.status_code == HTTPStatus.CREATED, response.text
    return response.json()


async def test_ports_must_be_allowed(
    harness: ToolhubAdminApp, admin: LoggedIn, test_settings: Settings
) -> None:
    """规则的端口不在 TOOLHUB_ALLOWED_PORTS 里时永远匹配不上（5.2 先拒绝），录入时就报错。"""
    response = await admin.client.post(RULES, json={"host": "api.example.com", "port": 9000})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "EGRESS_RULE_INVALID"
    assert "9000" in response.json()["detail"]
    out = await _created(admin, port=8443)
    moved = await _patch(admin, out, {"port": 9000})
    assert moved.status_code == HTTPStatus.BAD_REQUEST
    # 配置收紧以后：端口不变的修改照常
    async with build_toolhub_admin_app(test_settings) as strict:
        strict.memory.rules[out["id"]] = harness.memory.rules[out["id"]]
        manager = await strict.iam.login_as("admin", permissions=MANAGE)
        changed = await _patch(manager, out, {"enabled": False, "note": "停用"})
        assert changed.status_code == HTTPStatus.OK
        again = await _patch(manager, changed.json(), {"port": None})
        assert again.status_code == HTTPStatus.OK
        assert again.json()["port"] == 443
        http = await manager.client.post(RULES, json={"scheme": "http", "host": "10.0.0.5"})
        assert http.status_code == HTTPStatus.BAD_REQUEST


async def _patch(admin: LoggedIn, out: dict[str, Any], body: dict[str, Any]) -> Any:
    headers = {"If-Match": out["etag"]}
    return await admin.client.patch(f"{RULES}/{out['id']}", json=body, headers=headers)


async def test_update_rule(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    out = await _created(admin, note="旧备注")
    harness.audit.rows.clear()
    response = await _patch(admin, out, {"scheme": "http", "port": None, "note": None})
    assert response.status_code == HTTPStatus.OK
    changed = response.json()
    assert response.headers["ETag"] == changed["etag"] != out["etag"]
    assert (changed["scheme"], changed["port"], changed["note"]) == ("http", 80, None)
    (audit,) = harness.audit.rows
    assert audit.summary["changes"] == {
        "scheme": {"old": "https", "new": "http"},
        "port": {"old": 443, "new": 80},
        "note": {"old": "旧备注", "new": None},
    }


async def test_absent_port_is_kept(admin: LoggedIn) -> None:
    out = await _created(admin, port=8443)
    changed = (await _patch(admin, out, {"enabled": False})).json()
    assert (changed["port"], changed["enabled"]) == (8443, False)


async def test_update_needs_if_match_and_checks(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    out = await _created(admin)
    url = f"{RULES}/{out['id']}"
    missing = await admin.client.patch(url, json={"enabled": False})
    assert missing.status_code == HTTPStatus.PRECONDITION_REQUIRED
    invalid = await _patch(admin, out, {"path_prefix": "/a%2Fb"})
    assert invalid.status_code == HTTPStatus.BAD_REQUEST
    other = await _created(admin, host="other.example.com")
    duplicate = await _patch(admin, other, {"host": "api.example.com"})
    assert duplicate.status_code == HTTPStatus.CONFLICT
    assert duplicate.json()["code"] == "EGRESS_RULE_DUPLICATE"


async def test_noop_update(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    out = await _created(admin)
    harness.audit.rows.clear()
    response = await _patch(admin, out, {"host": "API.example.com", "port": 443})
    assert response.json()["etag"] == out["etag"]
    assert harness.audit.rows == []


async def test_delete_rule(harness: ToolhubAdminApp, admin: LoggedIn) -> None:
    out = await _created(admin)
    response = await admin.client.delete(f"{RULES}/{out['id']}")
    assert response.status_code == HTTPStatus.NO_CONTENT
    assert harness.memory.rules == {}
    assert harness.actions()[-1] == "toolhub.egress_rule.delete"
    again = await admin.client.delete(f"{RULES}/{out['id']}")
    assert again.status_code == HTTPStatus.NOT_FOUND
    assert again.json()["code"] == "EGRESS_RULE_NOT_FOUND"
