"""工具中心接口模型共用的类型、校验与规范化函数（docs/design/toolhub-v1.md 第 3.2、5、6、9 节）。

- 请求体模型都继承 ToolhubInput（extra="forbid"）：拼错的字段、PATCH 里不能改的字段
  （alias、tool_id）直接 422，不会被悄悄忽略；
- 密钥（令牌、请求头的值、密码、MCP 服务地址）用 SecretStr：OpenAPI 里是 writeOnly 的 password，
  repr 和 model_dump 都是 ******，取原文要 get_secret_value()。校验报错的说明里不带取值；
- 请求头名的语法和黑名单、服务地址（5.2）、白名单规则（5.3）有专门的 400 错误码，由服务层用
  这里的函数检查，模型只限长度；
- normalize_host、normalize_origin 是存库和比对的唯一口径：白名单的 host、凭据的 allowed_origin
  存规范化后的值，执行时对请求地址用同一个函数再算一遍再比。
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from typing import Annotated, Literal
from urllib.parse import SplitResult, urlsplit

import idna
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr

from app.core.errors import ProblemDetail
from app.core.etag import compute_etag
from app.core.schemas import BaseSchema
from app.toolhub.enums import EgressScheme, WarningCode
from app.toolhub.tables import (
    ALIAS_PATTERN,
    DEFINITION_HASH_LENGTH,
    HEADER_NAME_MAX_LENGTH,
    HOST_MAX_LENGTH,
    ID_MAX_LENGTH,
    MAX_CONCURRENCY_MAX,
    MAX_CONCURRENCY_MIN,
    OPERATION_NAME_PATTERN,
    ORIGIN_MAX_LENGTH,
    PORT_MAX,
    PORT_MIN,
    RATE_LIMIT_MAX,
    RATE_LIMIT_MIN,
    RESERVED_OPERATION_NAMES,
    TIMEOUT_MS_MAX,
    TIMEOUT_MS_MIN,
)

# 令牌、请求头的值、密码（3.2）；MCP 服务地址按密钥处理（15.1 第 9 条）
SECRET_VALUE_MAX_LENGTH = 4096
SERVER_URL_MAX_LENGTH = 2048
DEFINITION_HASH_PATTERN = rf"^[0-9a-f]{{{DEFINITION_HASH_LENGTH}}}$"
DEFAULT_PORTS = {EgressScheme.HTTPS.value: 443, EgressScheme.HTTP.value: 80}

# RFC 9110 的 token
_HEADER_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
# MCP 认证请求头不能用的名字（3.2），另加 Keep-Alive、TE、Trailer 三个逐跳头，和 5.4 对齐
MCP_FORBIDDEN_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "upgrade",
        "te",
        "trailer",
        "mcp-protocol-version",
    }
)
MCP_FORBIDDEN_HEADER_PREFIXES = ("proxy-", "mcp-")
# HTTP 请求节点和 HTTP 凭据的请求头不能用的名字（5.4）
HTTP_FORBIDDEN_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "upgrade",
        "te",
        "trailer",
    }
)
HTTP_FORBIDDEN_HEADER_PREFIXES = ("proxy-",)

_CONTROL_CHARS = frozenset("\r\n\x00")
# 主机名的一段（LDH）；最后一段是数字或 0x 开头时，浏览器和部分库会按 IP 解析（如 2130706433）
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_NUMERIC_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*")
_IPV6_BRACKETS = ("[", "]")


class ToolhubInput(BaseSchema):
    """请求体的基类：未知字段一律 422。"""

    model_config = ConfigDict(extra="forbid")


def _reject_control(value: SecretStr) -> SecretStr:
    """密钥会原样放进请求头，不能有回车、换行和空字符（3.2）。"""
    if _CONTROL_CHARS.intersection(value.get_secret_value()):
        raise ValueError("不能包含回车、换行或空字符")
    return value


def _not_reserved_operation(value: str) -> str:
    if value in RESERVED_OPERATION_NAMES:
        raise ValueError("操作名不能是「.」或「..」")
    return value


def blank_to_none(value: str | None) -> str | None:
    """说明、备注填空白等于没填：库里不存空串。"""
    return value or None


def unique_items(values: list[str]) -> list[str]:
    if len(set(values)) != len(values):
        raise ValueError("不能有重复项")
    return values


def unique_header_names(names: Iterable[str]) -> None:
    """请求头名不区分大小写，X-Key 和 x-key 算重复。"""
    lowered = [name.lower() for name in names]
    if len(set(lowered)) != len(lowered):
        raise ValueError("请求头名不能重复（不区分大小写）")


def reject_nulls(model: BaseModel, nullable: frozenset[str]) -> None:
    """PATCH 模型：不传的字段不改；nullable 里的字段传 null 表示清空，其余字段不能传 null。"""
    nulls = sorted(
        name for name in model.model_fields_set - nullable if getattr(model, name) is None
    )
    if nulls:
        raise ValueError(f"这些字段不能为 null：{'、'.join(nulls)}")


SecretValue = Annotated[
    SecretStr,
    Field(min_length=1, max_length=SECRET_VALUE_MAX_LENGTH),
    AfterValidator(_reject_control),
]
ServerUrl = Annotated[
    SecretStr,
    Field(min_length=1, max_length=SERVER_URL_MAX_LENGTH),
    AfterValidator(_reject_control),
]
HeaderName = Annotated[str, Field(min_length=1, max_length=HEADER_NAME_MAX_LENGTH)]
OperationName = Annotated[
    str, Field(pattern=OPERATION_NAME_PATTERN), AfterValidator(_not_reserved_operation)
]
DefinitionHash = Annotated[str, Field(pattern=DEFINITION_HASH_PATTERN)]
Alias = Annotated[str, Field(pattern=ALIAS_PATTERN)]
ResourceId = Annotated[str, Field(min_length=1, max_length=ID_MAX_LENGTH)]
TimeoutMs = Annotated[int, Field(ge=TIMEOUT_MS_MIN, le=TIMEOUT_MS_MAX)]
MaxConcurrency = Annotated[int, Field(ge=MAX_CONCURRENCY_MIN, le=MAX_CONCURRENCY_MAX)]
RateLimit = Annotated[int, Field(ge=RATE_LIMIT_MIN, le=RATE_LIMIT_MAX)]
Port = Annotated[int, Field(ge=PORT_MIN, le=PORT_MAX)]


# ---------------------------------------------------------------- 请求头名


def is_header_token(name: str) -> bool:
    return _HEADER_TOKEN.fullmatch(name) is not None


def _header_allowed(name: str, forbidden: frozenset[str], prefixes: tuple[str, ...]) -> bool:
    lowered = name.lower()
    return is_header_token(name) and lowered not in forbidden and not lowered.startswith(prefixes)


def is_mcp_auth_header_allowed(name: str) -> bool:
    """MCP 认证请求头名合规（3.2）；不合规时服务层报 400 HEADER_NOT_ALLOWED。"""
    return _header_allowed(name, MCP_FORBIDDEN_HEADERS, MCP_FORBIDDEN_HEADER_PREFIXES)


def is_http_header_allowed(name: str) -> bool:
    """HTTP 请求节点的请求头、HTTP 凭据的 header_name 合规（5.4）。"""
    return _header_allowed(name, HTTP_FORBIDDEN_HEADERS, HTTP_FORBIDDEN_HEADER_PREFIXES)


# ---------------------------------------------------------------- 主机与源


def _ip_literal(host: str) -> str | None:
    """IP 字面量返回标准写法；带区域 ID（fe80::1%eth0）的不认，按主机名处理后报错。"""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    return None if "%" in host else str(address)


def _to_punycode(host: str) -> str:
    try:
        return idna.encode(host).decode("ascii")
    except (idna.IDNAError, UnicodeError) as exc:
        raise ValueError("国际化域名不合法") from exc


def normalize_host(raw: str) -> str:
    """主机规范化：小写、去掉末尾的一个点、国际化域名转 punycode（和 httpx 发请求时的编码一致）。

    IP 字面量返回标准写法，IPv6 不带方括号。不合法时抛 ValueError（说明里不带取值）。
    """
    host = raw.strip()
    if host.startswith(_IPV6_BRACKETS[0]) and host.endswith(_IPV6_BRACKETS[1]):
        host = host[1:-1]
    literal = _ip_literal(host)
    if literal is not None:
        return literal
    host = host.removesuffix(".").lower()
    if not host.isascii():
        host = _to_punycode(host)
    labels = host.split(".")
    if len(host) > HOST_MAX_LENGTH or not all(_HOST_LABEL.fullmatch(part) for part in labels):
        raise ValueError("主机名不合法")
    if _NUMERIC_LABEL.fullmatch(labels[-1]):
        raise ValueError("主机名不合法：最后一段是数字，可能是非标准写法的 IP")
    return host


def _origin(parts: SplitResult) -> str:
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise ValueError("协议只能是 https 或 http")
    if "@" in parts.netloc:
        raise ValueError("地址里不能带用户名和密码")
    if not parts.hostname:
        raise ValueError("地址缺少主机名")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("端口不合法") from exc
    port = DEFAULT_PORTS[scheme] if port is None else port
    if port < PORT_MIN:
        raise ValueError("端口不合法")
    host = normalize_host(parts.hostname)
    shown = f"[{host}]" if ":" in host else host
    return f"{scheme}://{shown}:{port}"


def _split(raw: str) -> SplitResult:
    value = raw.strip()
    if not value.isprintable() or " " in value:
        raise ValueError("地址里不能有空白或控制字符")
    return urlsplit(value)


def normalize_origin(raw: str) -> str:
    """规范成 scheme://host:port（端口总是写出来）。只接受源本身：路径只能为空或 /，
    不能带查询串和片段。不合法时抛 ValueError。"""
    parts = _split(raw)
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("只能是 scheme://host:port，不能带路径、查询串或片段")
    return _origin(parts)


def origin_of(url: str) -> str:
    """完整地址的源，写法同 normalize_origin；路径、查询串不看。"""
    return _origin(_split(url))


def _origin_field(value: str) -> str:
    origin = normalize_origin(value)
    if len(origin) > ORIGIN_MAX_LENGTH:
        raise ValueError(f"规范化后超过 {ORIGIN_MAX_LENGTH} 个字符")
    return origin


Origin = Annotated[
    str, Field(min_length=1, max_length=ORIGIN_MAX_LENGTH), AfterValidator(_origin_field)
]


def row_etag(table: str, row_id: str, version: int) -> str:
    """修改接口的 ETag：表名、行 id 和 version 一起算，不同的行不会撞上同一个值。

    响应体的 etag 和响应头的 ETag 都用它；修改时用 core 的 assert_if_match 比对。
    """
    return compute_etag(f"{table}:{row_id}:{version}")


# ---------------------------------------------------------------- 共用的响应模型


class ToolhubWarning(BaseSchema):
    """同步、连接测试的提示；params 的键见 WarningCode 的说明。"""

    code: WarningCode
    params: dict[str, str | int] = Field(default_factory=dict)


class ServerInfoOut(BaseSchema):
    """服务自报的信息，只用于显示。"""

    name: str | None = None
    title: str | None = None
    version: str | None = None


class OperationAnnotationsOut(BaseSchema):
    """MCP 的 ToolAnnotations，字段名转成下划线写法。都是不可信的提示（3.6）。"""

    title: str | None = None
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    idempotent_hint: bool | None = None
    open_world_hint: bool | None = None


class ToolhubReferenceOut(BaseSchema):
    """被当前线上版本引用的一处（7.3 的 ToolhubReference，可直接 model_validate 数据类）。"""

    kind: Literal["binding", "http_credential"]
    target_id: str = Field(description="binding_id 或 credential_id")
    agent_id: str
    agent_name: str
    agent_version_id: str
    version: int
    operations: list[str] | None = Field(
        default=None, description="工具节点用到的操作；null 表示智能体节点整体使用"
    )


class ToolhubInUseProblem(ProblemDetail):
    """删除被线上版本引用的工具、绑定、HTTP 凭据，或从绑定里去掉在用的操作时的 409。"""

    references: list[ToolhubReferenceOut] | None = Field(
        default=None, description="只有 TOOL_IN_USE、TOOL_BINDING_IN_USE、CREDENTIAL_IN_USE 带"
    )
