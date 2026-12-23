"""工具中心接口模型的关键约束（docs/design/toolhub-v1.md 第 3.2、5、6、7、9 节）。

- 别名、操作名、哈希的正则，超时、限流、端口的范围，启用操作和请求头的个数与去重；
- 认证和 HTTP 凭据按 kind 区分（discriminated union），未知字段一律 422；
- 密钥只写不读：SecretStr 的 repr、model_dump 是 ******，全部响应模型里没有密钥和完整地址字段；
- PATCH 的 null 语义、源和主机的规范化、请求头名的黑名单、409 IN_USE 带 references。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import SecretStr, TypeAdapter, ValidationError

from app.toolhub.errors import tool_binding_in_use, tool_in_use
from app.toolhub.router import router
from app.toolhub.schemas import (
    EgressRuleCreateIn,
    EgressRuleUpdateIn,
    HttpCredentialCreateIn,
    HttpCredentialUpdateIn,
    OperationApproveIn,
    ToolBindingCreateIn,
    ToolBindingUpdateIn,
    ToolConnectionIn,
    ToolCreateIn,
    ToolUpdateIn,
)
from app.toolhub.schemas.bindings import BearerCredentialIn, HeadersCredentialIn
from app.toolhub.schemas.common import (
    is_http_header_allowed,
    is_mcp_auth_header_allowed,
    normalize_host,
    normalize_origin,
    origin_of,
    row_etag,
)
from app.toolhub.schemas.http_credentials import (
    BasicCredentialCreateIn,
    BasicSecretIn,
    BearerCredentialCreateIn,
    HeaderCredentialCreateIn,
)
from app.toolhub.schemas.tools import BearerAuthIn, HeadersAuthIn, NoAuthIn

pytestmark = pytest.mark.unit

HASH = "a" * 64
TOKEN = "sk-live-0123456789abcdef"
CREDENTIAL = TypeAdapter(HttpCredentialCreateIn)

# 响应模型里不能出现的字段：密钥原文、密文、完整地址
SECRET_FIELDS = frozenset(
    {
        "token",
        "password",
        "value",
        "secret",
        "secret_enc",
        "server_url",
        "server_url_enc",
        "config_override",
        "headers",
    }
)


def _tool(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "name": "工单系统",
        "server_url": "https://mcp.example.com/mcp?key=abc",
        "auth": {"kind": "bearer", "token": TOKEN},
    }
    return values | overrides


def _binding(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {"tool_id": "tool_0193", "enabled_operations": ["search"]}
    return values | overrides


# ---------------------------------------------------------------- 正则与范围


@pytest.mark.parametrize("alias", ["a", "crm", "crm_v2", "a1", "a" * 16, "a_b"])
def test_alias_accepts_lowercase_prefix(alias: str) -> None:
    assert ToolBindingCreateIn.model_validate(_binding(alias=alias)).alias == alias


@pytest.mark.parametrize("alias", ["", "1crm", "_crm", "crm_", "Crm", "crm-x", "a" * 17, "工具"])
def test_alias_rejects_invalid(alias: str) -> None:
    with pytest.raises(ValidationError):
        ToolBindingCreateIn.model_validate(_binding(alias=alias))


@pytest.mark.parametrize("name", ["search", "files.read", "get-user", "A_b.c-1", "x" * 128])
def test_operation_name_accepts_mcp_names(name: str) -> None:
    assert ToolBindingCreateIn.model_validate(_binding(enabled_operations=[name]))


@pytest.mark.parametrize("name", ["", ".", "..", "a b", "x" * 129, "查询", "a/b"])
def test_operation_name_rejects_invalid(name: str) -> None:
    with pytest.raises(ValidationError):
        ToolBindingCreateIn.model_validate(_binding(enabled_operations=[name]))


def test_enabled_operations_count_and_duplicates() -> None:
    """可以不传：技能不选操作。别的工具没选时，服务层报 TOOL_OPERATIONS_REQUIRED。"""
    assert ToolBindingCreateIn.model_validate(
        _binding(enabled_operations=[f"op{i}" for i in range(50)])
    )
    assert ToolBindingCreateIn.model_validate({"tool_id": "tool_0193"}).enabled_operations == []
    for bad in ([f"op{i}" for i in range(51)], ["search", "search"]):
        with pytest.raises(ValidationError):
            ToolBindingCreateIn.model_validate(_binding(enabled_operations=bad))


@pytest.mark.parametrize(
    ("value", "ok"), [(999, False), (1000, True), (300_000, True), (300_001, False)]
)
def test_timeout_ms_range(value: int, ok: bool) -> None:
    if ok:
        assert ToolCreateIn.model_validate(_tool(timeout_ms=value)).timeout_ms == value
        return
    with pytest.raises(ValidationError):
        ToolCreateIn.model_validate(_tool(timeout_ms=value))


def test_tool_defaults_and_limits() -> None:
    tool = ToolCreateIn.model_validate(_tool())
    assert (tool.timeout_ms, tool.credential_mode, tool.operations) == (30_000, "shared", [])
    for field, bad in (
        ("max_concurrency", 0),
        ("max_concurrency", 101),
        ("rate_limit_per_minute", 6001),
    ):
        with pytest.raises(ValidationError):
            ToolUpdateIn.model_validate({field: bad})
    assert ToolUpdateIn.model_validate({"max_concurrency": 100, "rate_limit_per_minute": 6000})


def test_operation_choices_need_hex_hash_and_unique_names() -> None:
    choice = {"name": "search", "definition_hash": HASH, "enabled": True, "side_effect": False}
    assert ToolCreateIn.model_validate(_tool(operations=[choice])).operations[0].name == "search"
    for bad_hash in ("A" * 64, "a" * 63, "g" * 64):
        with pytest.raises(ValidationError):
            ToolCreateIn.model_validate(_tool(operations=[choice | {"definition_hash": bad_hash}]))
    with pytest.raises(ValidationError):
        ToolCreateIn.model_validate(_tool(operations=[choice, choice]))
    with pytest.raises(ValidationError):
        ToolCreateIn.model_validate(_tool(operations=[choice] * 201))
    with pytest.raises(ValidationError):
        OperationApproveIn.model_validate({"definition_hash": HASH, "side_effect": True})


def test_egress_rule_ranges_and_defaults() -> None:
    rule = EgressRuleCreateIn.model_validate({"host": "api.example.com", "note": "  "})
    assert (rule.scheme, rule.port, rule.path_prefix, rule.enabled, rule.note) == (
        "https",
        None,
        "/",
        True,
        None,
    )
    for bad in ({"port": 0}, {"port": 65536}, {"scheme": "ftp"}, {"host": ""}, {"host": "a" * 254}):
        with pytest.raises(ValidationError):
            EgressRuleCreateIn.model_validate({"host": "api.example.com"} | bad)


# ---------------------------------------------------------------- 按 kind 区分的写法


def test_tool_auth_is_discriminated_by_kind() -> None:
    headers = {"kind": "headers", "headers": [{"name": "X-Api-Key", "value": TOKEN}]}
    cases = (
        ({"kind": "none"}, NoAuthIn),
        ({"kind": "bearer", "token": TOKEN}, BearerAuthIn),
        (headers, HeadersAuthIn),
    )
    for auth, expected in cases:
        assert type(ToolCreateIn.model_validate(_tool(auth=auth)).auth) is expected
    for bad in (
        {"kind": "oauth"},
        {"kind": "none", "token": TOKEN},
        {"kind": "bearer"},
        {"kind": "headers", "headers": []},
        {"kind": "headers", "headers": [{"name": f"X-K{i}", "value": "v"} for i in range(6)]},
        {
            "kind": "headers",
            "headers": [{"name": "X-Key", "value": "a"}, {"name": "x-key", "value": "b"}],
        },
    ):
        with pytest.raises(ValidationError):
            ToolCreateIn.model_validate(_tool(auth=bad))


def test_http_credential_is_discriminated_by_kind() -> None:
    origin = "https://api.example.com"
    cases = (
        ({"kind": "bearer", "secret": {"token": TOKEN}}, BearerCredentialCreateIn),
        (
            {"kind": "basic", "secret": {"username": "bot", "password": TOKEN}},
            BasicCredentialCreateIn,
        ),
        (
            {"kind": "header", "header_name": "X-Api-Key", "secret": {"value": TOKEN}},
            HeaderCredentialCreateIn,
        ),
    )
    for body, expected in cases:
        parsed = CREDENTIAL.validate_python({"name": "CRM", "allowed_origin": origin} | body)
        assert type(parsed) is expected
        assert parsed.allowed_origin == "https://api.example.com:443"
    for bad in (
        {"kind": "header", "secret": {"value": TOKEN}},
        {"kind": "bearer", "header_name": "X-Api-Key", "secret": {"token": TOKEN}},
        {"kind": "bearer", "secret": {"value": TOKEN}},
        {"kind": "basic", "secret": {"username": "a:b", "password": TOKEN}},
        {"kind": "digest", "secret": {"token": TOKEN}},
    ):
        with pytest.raises(ValidationError):
            CREDENTIAL.validate_python({"name": "CRM", "allowed_origin": origin} | bad)


def test_binding_credential_shapes() -> None:
    bearer = ToolBindingCreateIn.model_validate(
        _binding(config_override={"credential": {"token": TOKEN}})
    )
    assert isinstance(bearer.config_override.credential, BearerCredentialIn)
    headers = {"credential": {"headers": {"X-Api-Key": TOKEN}}}
    parsed = ToolBindingCreateIn.model_validate(_binding(config_override=headers))
    assert isinstance(parsed.config_override.credential, HeadersCredentialIn)
    assert (
        ToolBindingCreateIn.model_validate(_binding(config_override={})).config_override.credential
        is None
    )
    for bad in (
        {"credential": {"token": TOKEN, "headers": {"X-Api-Key": TOKEN}}},
        {"credential": {"headers": {}}},
        {"credential": {"headers": {"X-Key": "a", "x-key": "b"}}},
        {"token": TOKEN},
    ):
        with pytest.raises(ValidationError):
            ToolBindingCreateIn.model_validate(_binding(config_override=bad))


def test_http_credential_update_secret_shapes() -> None:
    update = HttpCredentialUpdateIn.model_validate(
        {"secret": {"username": "bot", "password": TOKEN}}
    )
    assert isinstance(update.secret, BasicSecretIn)
    with pytest.raises(ValidationError):
        HttpCredentialUpdateIn.model_validate({"kind": "bearer"})
    with pytest.raises(ValidationError):
        HttpCredentialUpdateIn.model_validate({"header_name": "X-Other"})


# ---------------------------------------------------------------- 密钥


@pytest.mark.parametrize("bad", ["", "a\rb", "a\nb", "a\x00b", "x" * 4097])
def test_secret_values_reject_control_chars_and_overflow(bad: str) -> None:
    with pytest.raises(ValidationError):
        ToolCreateIn.model_validate(_tool(auth={"kind": "bearer", "token": bad}))


def test_secrets_are_masked_and_not_echoed() -> None:
    tool = ToolCreateIn.model_validate(_tool())
    assert isinstance(tool.server_url, SecretStr)
    assert isinstance(tool.auth, BearerAuthIn)
    assert tool.auth.token.get_secret_value() == TOKEN
    dumped = str(tool.model_dump()) + repr(tool)
    assert TOKEN not in dumped
    assert "key=abc" not in dumped
    with pytest.raises(ValidationError) as exc_info:
        ToolCreateIn.model_validate(_tool(auth={"kind": "bearer", "token": f"{TOKEN}\n{TOKEN}"}))
    assert TOKEN not in str([err["msg"] for err in exc_info.value.errors()])


def _schemas(model: Any) -> Iterator[dict[str, Any]]:
    schema = TypeAdapter(model).json_schema(mode="serialization")
    yield schema
    yield from schema.get("$defs", {}).values()


def _response_models() -> list[Any]:
    routes = [ctx.original_route for ctx in iter_route_contexts(router.routes)]
    models = [
        route.response_model
        for route in routes
        if isinstance(route, APIRoute) and route.response_model is not None
    ]
    assert len(models) >= 20, "没有找到工具中心的响应模型"
    return models


def test_response_models_have_no_secret_fields() -> None:
    leaked: list[str] = []
    for model in _response_models():
        for schema in _schemas(model):
            properties = schema.get("properties", {})
            leaked += [
                f"{schema.get('title')}.{name}" for name in properties if name in SECRET_FIELDS
            ]
            leaked += [
                f"{schema.get('title')}.{name}"
                for name, prop in properties.items()
                if prop.get("writeOnly") or prop.get("format") == "password"
            ]
    assert leaked == []


# ---------------------------------------------------------------- PATCH


def test_patch_null_semantics_and_immutable_fields() -> None:
    assert ToolUpdateIn.model_validate({"description": None}).model_fields_set == {"description"}
    assert ToolUpdateIn.model_validate({"description": "  "}).description is None
    with pytest.raises(ValidationError, match="name"):
        ToolUpdateIn.model_validate({"name": None})
    assert (
        ToolBindingUpdateIn.model_validate({"rate_limit_per_minute": None}).rate_limit_per_minute
        is None
    )
    for bad in ({"alias": "crm"}, {"tool_id": "tool_x"}, {"enabled_operations": None}):
        with pytest.raises(ValidationError):
            ToolBindingUpdateIn.model_validate(bad)
    assert EgressRuleUpdateIn.model_validate({"port": None, "note": None}).model_fields_set == {
        "port",
        "note",
    }
    with pytest.raises(ValidationError):
        EgressRuleUpdateIn.model_validate({"host": None})
    with pytest.raises(ValidationError):
        ToolConnectionIn.model_validate({})
    assert ToolConnectionIn.model_validate({"auth": {"kind": "none"}}).server_url is None


# ---------------------------------------------------------------- 规范化与请求头名


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://API.Example.com", "https://api.example.com:443"),
        ("https://api.example.com.:8443/", "https://api.example.com:8443"),
        ("http://10.0.0.5:8080", "http://10.0.0.5:8080"),
        ("https://例子.中国", "https://xn--fsqu00a.xn--fiqs8s:443"),
        ("https://[FD00::1]", "https://[fd00::1]:443"),
    ],
)
def test_normalize_origin(raw: str, expected: str) -> None:
    assert normalize_origin(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "ftp://a.example.com",
        "https://user:pw@a.example.com",
        "https://a.example.com/v1",
        "https://a.example.com?x=1",
        "https://a.example.com#frag",
        "https://2130706433",
        "https://0x7f.0.0.1",
        "https://a_b.example.com",
        "https://a.example.com:0",
        "https://a.example.com:99999",
        "https://a b.example.com",
        "https://",
    ],
)
def test_normalize_origin_rejects(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_origin(raw)


def test_origin_of_full_url_and_host() -> None:
    assert origin_of("https://Mcp.Example.com/mcp/v1?token=abc") == "https://mcp.example.com:443"
    assert normalize_host("Bücher.Example") == "xn--bcher-kva.example"
    assert normalize_host("[::FFFF:10.0.0.1]") == "::ffff:10.0.0.1"
    with pytest.raises(ValueError):
        origin_of("https://user@mcp.example.com/mcp")


def test_header_name_rules() -> None:
    for name in ("X-Api-Key", "Authorization", "x-tenant"):
        assert is_mcp_auth_header_allowed(name)
        assert is_http_header_allowed(name)
    for name in ("Host", "content-length", "Connection", "Upgrade", "Proxy-Authorization", "TE"):
        assert not is_mcp_auth_header_allowed(name)
        assert not is_http_header_allowed(name)
    for name in ("Mcp-Session-Id", "MCP-Protocol-Version"):
        assert not is_mcp_auth_header_allowed(name)
        assert is_http_header_allowed(name)
    for name in ("X Bad", "X-Key\r\n", "", "名字"):
        assert not is_mcp_auth_header_allowed(name)


def test_row_etag_changes_with_version_and_row() -> None:
    etag = row_etag("tool_binding", "bind_1", 1)
    assert etag == row_etag("tool_binding", "bind_1", 1)
    assert etag.startswith('"') and etag.endswith('"')
    assert (
        len({etag, row_etag("tool_binding", "bind_1", 2), row_etag("http_credential", "bind_1", 1)})
        == 3
    )


# ---------------------------------------------------------------- 409 带 references


@dataclass(frozen=True, slots=True)
class _Reference:
    """和 app/toolhub/references.py 的 ToolhubReference 同样的字段。"""

    kind: str
    target_id: str
    agent_id: str
    agent_name: str
    agent_version_id: str
    version: int
    operations: tuple[str, ...] | None


def test_in_use_errors_carry_references() -> None:
    refs = [
        _Reference("binding", "bind_1", "agt_1", "售前助手", "ver_3", 3, ("search",)),
        _Reference("binding", "bind_2", "agt_1", "售前助手", "ver_3", 3, None),
    ]
    error = tool_in_use(refs)
    assert (error.status_code, error.code) == (409, "TOOL_IN_USE")
    assert error.extensions["references"][0] == {
        "kind": "binding",
        "target_id": "bind_1",
        "agent_id": "agt_1",
        "agent_name": "售前助手",
        "agent_version_id": "ver_3",
        "version": 3,
        "operations": ["search"],
    }
    assert error.extensions["references"][1]["operations"] is None
    assert error.detail == "被 1 个智能体的当前版本使用"
    assert tool_binding_in_use([]).extensions["references"] == []
