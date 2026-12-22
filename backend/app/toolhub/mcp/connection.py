"""连一个 MCP 服务（docs/design/toolhub-v1.md 4.1、4.2）：Client 的参数、按协议版本选 mode。

- 传输：streamable_http_client(url, http_client=…, max_sse_event_size=4 MiB,
  keep_open_on_network_error=True)。后者让单次请求的网络错误变成这次请求的 ConnectionClosedError
  （原始的 httpx2 异常在 __cause__ 里），连接本身不断；它是传输的参数，传给 Client 会报错；
- Client：validate_tool_results=False（结构化结果由平台自己校验）、cache=None（不用 SDK 的响应缓存，
  列表总是现取）、input_required_max_rounds=0（服务要求额外输入时直接失败，4.5）、client_info 是
  agent-platform 加平台版本；不传采样、信息征询、根目录的回调，也就不声明这些能力；
- mode：2026-07-28 钉版本并把存着的 server_discovery 作为 prior_discover；更早的版本 "legacy"；
  不知道时 "auto"。连接测试、注册、同步一律 "auto"，顺带刷新协议版本。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from mcp import Client
from mcp.client import Transport
from mcp.client.streamable_http import streamable_http_client
from mcp_types import DiscoverResult, Implementation
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS, MODERN_PROTOCOL_VERSIONS
from pydantic import ValidationError

from app.core.config import Settings
from app.toolhub.execution.egress import CheckedTarget
from app.toolhub.mcp.transport import build_http_client
from app.toolhub.tables import TIMEOUT_MS_MAX

__all__ = ["AUTO_MODE", "CLIENT_NAME", "LEGACY_MODE", "ConnectSpec", "connect_mode", "open_client"]

logger = logging.getLogger(__name__)

CLIENT_NAME = "agent-platform"
AUTO_MODE = "auto"
LEGACY_MODE = "legacy"
_MS_PER_SECOND = 1000
# 没有按调用设读超时的请求（建连、旧协议的 GET 流）用的读超时：工具超时的上限再多 1 秒
DEFAULT_READ_TIMEOUT_SECONDS = TIMEOUT_MS_MAX / _MS_PER_SECOND + 1


@dataclass(frozen=True, slots=True)
class ConnectSpec:
    """连接要的东西，都是解密后的；不要打进日志。"""

    url: str
    headers: tuple[tuple[str, str], ...]
    target: CheckedTarget
    mode: str = AUTO_MODE
    prior_discover: DiscoverResult | None = None


def _prior_discover(raw: Mapping[str, Any] | None) -> DiscoverResult | None:
    if raw is None:
        return None
    try:
        return DiscoverResult.model_validate(raw)
    except ValidationError:
        logger.warning("存着的 server_discovery 解析不了，改为探测协议版本")
        return None


def connect_mode(
    protocol_version: str | None, server_discovery: Mapping[str, Any] | None
) -> tuple[str, DiscoverResult | None]:
    """按工具上存的协议版本选 mode（4.2）；钉 2026-07-28 但 discovery 解析不了时退回 auto。"""
    if protocol_version in MODERN_PROTOCOL_VERSIONS:
        prior = _prior_discover(server_discovery)
        return (protocol_version, prior) if prior is not None else (AUTO_MODE, None)
    if protocol_version in HANDSHAKE_PROTOCOL_VERSIONS:
        return LEGACY_MODE, None
    return AUTO_MODE, None


def _client(spec: ConnectSpec, settings: Settings, transport: Transport) -> Client:
    return Client(
        transport,
        mode=spec.mode,
        prior_discover=spec.prior_discover,
        read_timeout_seconds=DEFAULT_READ_TIMEOUT_SECONDS,
        client_info=Implementation(name=CLIENT_NAME, version=settings.app_version),
        validate_tool_results=False,
        cache=None,
        input_required_max_rounds=0,
    )


@asynccontextmanager
async def open_client(spec: ConnectSpec, settings: Settings) -> AsyncIterator[Client]:
    """建连（auto 时探测版本，legacy 时握手），退出时关会话和 HTTP 客户端。

    SDK 在里面开了任务组：进入和退出必须在同一个任务里（连接池为此给每个连接一个任务）。
    """
    http = build_http_client(
        settings,
        target=spec.target,
        headers=spec.headers,
        read_timeout=DEFAULT_READ_TIMEOUT_SECONDS,
    )
    async with http:
        transport = streamable_http_client(
            spec.url,
            http_client=http,
            max_sse_event_size=settings.toolhub_mcp_max_sse_event_bytes,
            keep_open_on_network_error=True,
        )
        async with _client(spec, settings, transport) as mcp_client:
            yield mcp_client
