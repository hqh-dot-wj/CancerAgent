"""连接测试、注册、换连接、同步共用的连接步骤（docs/design/toolhub-v1.md 3.1–3.4，归 B1）。

- 请求里的认证转成 Connection：请求头名先过 3.2 的黑名单（400 HEADER_NOT_ALLOWED）；
- 地址：写法不合规、或不符合 5.2（execution/egress.py 的 check_target_url，按模块属性调用，
  测试可以 monkeypatch）都是 400 TOOL_URL_NOT_ALLOWED，说明里不带完整地址；
- discover：mode 一律 auto（顺带刷新协议版本），建连加取完整列表整体限时
  TOOLHUB_CONNECTION_TEST_TIMEOUT_SECONDS（15 秒），失败抛 DiscoveryError，说明已脱敏；
- 存着的连接（地址、凭据）解密后才能用，AAD 对不上时抛 CryptoError。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from pydantic import SecretStr

from app.core.config import Settings
from app.core.crypto import EnvelopeCipher, redact_text
from app.toolhub.enums import AuthKind
from app.toolhub.errors import header_not_allowed, tool_url_not_allowed
from app.toolhub.execution import egress
from app.toolhub.execution.egress import CheckedTarget, TargetNotAllowedError
from app.toolhub.execution.secrets import (
    SecretColumn,
    decrypt_secret,
    encrypt_secret,
    header_values_secret,
    mcp_auth_headers,
    mcp_secret_hint,
    mcp_secrets,
    url_hint,
    url_secrets,
)
from app.toolhub.mcp.connection import ConnectSpec, open_client
from app.toolhub.mcp.contracts import McpFailure
from app.toolhub.mcp.discovery import (
    ServerFacts,
    ToolListing,
    fetch_tools,
    normalize_tools,
    server_facts,
)
from app.toolhub.mcp.errors import classify_error
from app.toolhub.mcp.transport import CallProbe, probing
from app.toolhub.schemas.common import is_mcp_auth_header_allowed, origin_of
from app.toolhub.schemas.tools import BearerAuthIn, HeadersAuthIn, ToolAuthIn
from app.toolhub.tables import InstalledToolTable

__all__ = [
    "Connection",
    "Discovery",
    "DiscoveryError",
    "EncryptedConnection",
    "check_url",
    "connection_from_input",
    "discover",
    "encrypt_connection",
    "store_connection",
    "stored_connection",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Connection:
    """解密后的连接：完整地址和凭据明文，不要打进日志、审计和响应。"""

    url: str
    auth_kind: AuthKind
    header_names: tuple[str, ...]
    secret: str | None  # bearer 是令牌；headers 是 {请求头名: 值} 的 JSON

    def headers(self) -> tuple[tuple[str, str], ...]:
        return mcp_auth_headers(self.auth_kind.value, self.header_names, self.secret)

    def secrets(self) -> tuple[str, ...]:
        """要脱敏的明文：凭据、地址里的密钥段和整条地址；长的在前，免得短的先替换后长的遮不住。"""
        found = [
            *mcp_secrets(self.auth_kind.value, self.header_names, self.secret),
            *url_secrets(self.url),
            self.url,
        ]
        return tuple(sorted(dict.fromkeys(found), key=len, reverse=True))

    def hint(self) -> str | None:
        return mcp_secret_hint(self.auth_kind.value, self.header_names, self.secret)


@dataclass(frozen=True, slots=True)
class EncryptedConnection:
    """写进 installed_tool 的连接列。"""

    server_origin: str
    server_url_enc: str
    server_url_hint: str
    auth_kind: str
    auth_header_names: list[str]
    secret_enc: str | None
    secret_hint: str | None


@dataclass(frozen=True, slots=True)
class Discovery:
    facts: ServerFacts
    listing: ToolListing
    target: CheckedTarget


class DiscoveryError(Exception):
    """连不上，或返回的不是合法的 MCP 响应；message 已脱敏，可以直接放进 502 的 detail。"""

    def __init__(self, message: str, failure: McpFailure) -> None:
        super().__init__(message)
        self.failure = failure  # 4.5 表里的类别，只用于日志和测试，不进响应


def _plain(value: SecretStr) -> str:
    return value.get_secret_value()


def connection_from_input(server_url: SecretStr, auth: ToolAuthIn) -> Connection:
    url = _plain(server_url).strip()
    if isinstance(auth, BearerAuthIn):
        return Connection(url, AuthKind.BEARER, (), _plain(auth.token))
    if isinstance(auth, HeadersAuthIn):
        names = [header.name for header in auth.headers]
        rejected = next((name for name in names if not is_mcp_auth_header_allowed(name)), None)
        if rejected is not None:
            raise header_not_allowed(rejected)
        values = {header.name: _plain(header.value) for header in auth.headers}
        return Connection(url, AuthKind.HEADERS, tuple(values), header_values_secret(values))
    return Connection(url, AuthKind.NONE, (), None)


def stored_connection(tool: InstalledToolTable, cipher: EnvelopeCipher) -> Connection:
    """解密工具上存的地址和凭据；密文挪到了别的行（AAD 对不上）时抛 CryptoError。"""
    url = decrypt_secret(cipher, SecretColumn.TOOL_URL, tool.id, tool.server_url_enc or "")
    secret = (
        decrypt_secret(cipher, SecretColumn.TOOL_CREDENTIAL, tool.id, tool.secret_enc)
        if tool.secret_enc is not None
        else None
    )
    return Connection(url, AuthKind(tool.auth_kind), tuple(tool.auth_header_names), secret)


def encrypt_connection(
    connection: Connection, cipher: EnvelopeCipher, tool_id: str, *, origin: str
) -> EncryptedConnection:
    secret_enc = (
        encrypt_secret(cipher, SecretColumn.TOOL_CREDENTIAL, tool_id, connection.secret)
        if connection.secret is not None
        else None
    )
    return EncryptedConnection(
        server_origin=origin,
        server_url_enc=encrypt_secret(cipher, SecretColumn.TOOL_URL, tool_id, connection.url),
        server_url_hint=url_hint(connection.url),
        auth_kind=connection.auth_kind.value,
        auth_header_names=list(connection.header_names),
        secret_enc=secret_enc,
        secret_hint=connection.hint(),
    )


def store_connection(tool: InstalledToolTable, columns: EncryptedConnection) -> None:
    tool.server_origin = columns.server_origin
    tool.server_url_enc = columns.server_url_enc
    tool.server_url_hint = columns.server_url_hint
    tool.auth_kind = columns.auth_kind
    tool.auth_header_names = columns.auth_header_names
    tool.secret_enc = columns.secret_enc
    tool.secret_hint = columns.secret_hint


async def check_url(url: str, settings: Settings) -> CheckedTarget:
    """地址的写法和 5.2 的规则；不通过时 400 TOOL_URL_NOT_ALLOWED。"""
    try:
        origin_of(url)
    except ValueError:
        raise tool_url_not_allowed("服务地址的写法不合规") from None
    try:
        return await egress.check_target_url(url, settings)
    except TargetNotAllowedError as exc:
        raise tool_url_not_allowed(str(exc)) from None


async def discover(
    connection: Connection,
    settings: Settings,
    *,
    target: CheckedTarget,
    tool_names: tuple[str, ...] = (),
) -> Discovery:
    """建连（auto）、取完整的操作列表并规范化；tool_names 是别的工具名，用于可疑提示。"""
    spec = ConnectSpec(url=connection.url, headers=connection.headers(), target=target)
    budget = settings.toolhub_connection_test_timeout_seconds
    probe = CallProbe(read_timeout=budget)
    try:
        async with asyncio.timeout(budget):
            with probing(probe):
                async with open_client(spec, settings) as mcp_client:
                    facts = server_facts(mcp_client)
                    fetched = await fetch_tools(mcp_client)
    except Exception as exc:
        failure = classify_error(exc, probe)
        logger.info(
            "toolhub.discovery_failed",
            extra={"server_origin": target.origin, "failure": failure.failure},
        )
        message = redact_text(failure.message, connection.secrets())
        raise DiscoveryError(message, failure.failure) from None
    return Discovery(facts, normalize_tools(fetched, tool_names=tool_names), target)
