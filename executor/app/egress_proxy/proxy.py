"""沙箱侧的 CONNECT 处理（docs/design/executor-v1.md 6.2）。

一个连接一个请求，按顺序：
1. 读请求头，最多 HEAD_MAX_BYTES，超了或写法不对回 400，读超时回 408；
2. 认令牌：Proxy-Authorization 里的令牌算 SHA-256 后查授权，查不到、已撤销、已过期都回 407；
3. 方法不是 CONNECT、端口不是 443、IP 字面量回 403；主机名不合规回 400；
4. 域名不在这次授权里回 403；
5. 占隧道名额：这个令牌的并发满了回 429，流量用完回 403，全局满了回 503；
6. 解析一次，每个地址都过拒绝名单，有一个落在名单里就整个拒绝（403）；解析失败回 502；
7. 按顺序连校验过的地址，不再解析，每个都有超时；全部连不上回 502；
8. 回 200，之后原样双向转发。不查 SNI（13.4 接受的风险）。
每个连接结束时记一行日志，不记令牌、Proxy-Authorization 和哈希。
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import socket
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from http import HTTPStatus

from app.egress_proxy.logs import (
    AUTH_FAILED,
    BAD_REQUEST,
    CONNECT_FAILED,
    DENIED_ADDRESS,
    DENIED_DOMAIN,
    DENIED_IP_LITERAL,
    DENIED_METHOD,
    DENIED_PORT,
    HEAD_TIMEOUT,
    LIMIT_BYTES,
    LIMIT_TOTAL,
    LIMIT_TUNNELS,
    OK,
    RESOLVE_FAILED,
    TunnelRecord,
    log_tunnel,
    loggable_host,
)
from app.egress_proxy.policy import (
    AddressPolicy,
    IPAddress,
    domain_matches,
    host_well_formed,
    is_ip_literal,
    normalize_host,
)
from app.egress_proxy.protocol import ALLOWED_PORT
from app.egress_proxy.registry import Grant, LimitReached, Registry, Tunnel
from app.egress_proxy.relay import Streams, relay, shut
from app.egress_proxy.request import (
    ESTABLISHED,
    HEAD_END,
    ProxyRequest,
    Rejected,
    bad_request,
    error_response,
    parse_authority,
    parse_head,
    proxy_token,
    token_digest,
)

logger = logging.getLogger(__name__)

type Resolver = Callable[[str, int], Awaitable[Sequence[IPAddress]]]
type Connector = Callable[[IPAddress, int], Awaitable[Streams]]

HEAD_TIMEOUT_SECONDS = 10.0
RESOLVE_TIMEOUT_SECONDS = 5.0
CONNECT_TIMEOUT_SECONDS = 5.0
CONNECT_METHOD = "CONNECT"
IP_FAMILIES = frozenset({socket.AF_INET, socket.AF_INET6})

MESSAGES = {
    BAD_REQUEST: "请求不合规",
    HEAD_TIMEOUT: "请求头超时",
    AUTH_FAILED: "代理认证失败",
    DENIED_METHOD: "只接受 CONNECT",
    DENIED_PORT: "只能连 443 端口",
    DENIED_IP_LITERAL: "不能直接连 IP 地址",
    DENIED_DOMAIN: "域名不在本次执行的授权里",
    DENIED_ADDRESS: "域名解析到了不允许访问的地址",
    LIMIT_TUNNELS: "同时开着的隧道太多",
    LIMIT_BYTES: "本次执行的流量已经用完",
    LIMIT_TOTAL: "代理繁忙",
    RESOLVE_FAILED: "域名解析失败",
    CONNECT_FAILED: "连不上目标",
}
LIMIT_STATUS = {
    LIMIT_TUNNELS: HTTPStatus.TOO_MANY_REQUESTS,
    LIMIT_BYTES: HTTPStatus.FORBIDDEN,
    LIMIT_TOTAL: HTTPStatus.SERVICE_UNAVAILABLE,
}


async def resolve_tcp(host: str, port: int) -> list[IPAddress]:
    """系统解析器。主机名后面加一个点，按绝对域名解析，不套 resolv.conf 的 search 域。"""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(
        f"{host}.", port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
    )
    found: list[IPAddress] = []
    for family, _, _, _, sockaddr in infos:
        text = sockaddr[0]
        if family not in IP_FAMILIES or not isinstance(text, str):
            continue
        address = ipaddress.ip_address(text)  # 解不开抛 ValueError，按解析失败处理
        if address not in found:
            found.append(address)
    return found


async def open_tcp(address: IPAddress, port: int) -> Streams:
    """连一个校验过的地址：传的是 IP，AI_NUMERICHOST 保证不会再解析。"""
    return await asyncio.open_connection(str(address), port, flags=socket.AI_NUMERICHOST)


@dataclass(frozen=True, slots=True)
class Timeouts:
    head: float = HEAD_TIMEOUT_SECONDS
    resolve: float = RESOLVE_TIMEOUT_SECONDS
    connect: float = CONNECT_TIMEOUT_SECONDS  # 每个地址


class SandboxProxy:
    """沙箱 socket 上的 CONNECT 代理。解析器、连接器、地址策略都能注入，测试不碰真实网络。"""

    def __init__(
        self,
        registry: Registry,
        *,
        policy: AddressPolicy,
        resolver: Resolver = resolve_tcp,
        connector: Connector = open_tcp,
        timeouts: Timeouts | None = None,
    ) -> None:
        self._registry = registry
        self._policy = policy
        self._resolver = resolver
        self._connector = connector
        self._timeouts = timeouts if timeouts is not None else Timeouts()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """一个沙箱连接。异常都在这里收住：回错误响应、关连接、记一行日志。"""
        record = TunnelRecord()
        try:
            await self._serve((reader, writer), record)
        except Rejected as exc:
            record.result = exc.result
            writer.write(error_response(exc.status, MESSAGES[exc.result]))
        except Exception as exc:
            # 只记异常的类型：消息里可能带着请求的内容
            logger.error("沙箱连接出错：%s", type(exc).__name__)
        finally:
            shut(writer)
            log_tunnel(record)

    async def _serve(self, downstream: Streams, record: TunnelRecord) -> None:
        request = parse_head(await self._read_head(downstream[0]))
        grant = self._authenticate(request.authorization)
        record.execution_id = grant.execution_id
        host = self._check_target(request, record)
        if not domain_matches(host, grant.domains):
            raise Rejected(HTTPStatus.FORBIDDEN, DENIED_DOMAIN)
        tunnel = self._open_tunnel(grant)
        try:
            await self._run(tunnel, host, downstream, record)
        finally:
            self._registry.release(tunnel)
            record.bytes_up, record.bytes_down = tunnel.bytes_up, tunnel.bytes_down
            if tunnel.reason is not None:
                record.result = tunnel.reason

    async def _read_head(self, reader: asyncio.StreamReader) -> bytes:
        try:
            async with asyncio.timeout(self._timeouts.head):
                return await reader.readuntil(HEAD_END)
        except TimeoutError:
            raise Rejected(HTTPStatus.REQUEST_TIMEOUT, HEAD_TIMEOUT) from None
        except (asyncio.LimitOverrunError, asyncio.IncompleteReadError, OSError):
            raise bad_request() from None

    def _authenticate(self, authorization: str | None) -> Grant:
        token = proxy_token(authorization)
        grant = None if token is None else self._registry.authenticate(token_digest(token))
        if grant is None:
            raise Rejected(HTTPStatus.PROXY_AUTHENTICATION_REQUIRED, AUTH_FAILED)
        return grant

    def _check_target(self, request: ProxyRequest, record: TunnelRecord) -> str:
        """方法、端口和主机名的写法；返回规范化以后的主机名。"""
        if request.method != CONNECT_METHOD:
            raise Rejected(HTTPStatus.FORBIDDEN, DENIED_METHOD)
        raw_host, port = parse_authority(request.target)
        record.port = port
        host = normalize_host(raw_host)
        if host is None:
            raise bad_request()
        record.host = loggable_host(host)
        if is_ip_literal(host):
            raise Rejected(HTTPStatus.FORBIDDEN, DENIED_IP_LITERAL)
        if not host_well_formed(host):
            raise bad_request()
        if port != ALLOWED_PORT:
            raise Rejected(HTTPStatus.FORBIDDEN, DENIED_PORT)
        return host

    def _open_tunnel(self, grant: Grant) -> Tunnel:
        try:
            return self._registry.open_tunnel(grant)
        except LimitReached as exc:
            raise Rejected(LIMIT_STATUS[exc.result], exc.result) from None

    async def _run(
        self, tunnel: Tunnel, host: str, downstream: Streams, record: TunnelRecord
    ) -> None:
        tunnel.attach(downstream[1].transport)
        upstream = await self._dial(host, tunnel)
        if upstream is None:  # 解析、连接期间被撤销、过期或停机
            return
        try:
            tunnel.attach(upstream[1].transport)
            if tunnel.closed:
                return
            downstream[1].write(ESTABLISHED)
            tunnel.watch_idle()
            await relay(downstream, upstream, tunnel)
            record.result = OK
        finally:
            shut(upstream[1])

    async def _dial(self, host: str, tunnel: Tunnel) -> Streams | None:
        """解析一次，全部地址过拒绝名单，再按顺序连。隧道中途被关掉时返回 None。"""
        addresses = await self._resolve(host)
        if self._policy.denies_any(addresses):
            raise Rejected(HTTPStatus.FORBIDDEN, DENIED_ADDRESS)
        for address in addresses:
            if tunnel.closed:
                return None
            with contextlib.suppress(OSError, TimeoutError):
                async with asyncio.timeout(self._timeouts.connect):
                    return await self._connector(address, ALLOWED_PORT)
        if tunnel.closed:
            return None
        raise Rejected(HTTPStatus.BAD_GATEWAY, CONNECT_FAILED)

    async def _resolve(self, host: str) -> Sequence[IPAddress]:
        try:
            async with asyncio.timeout(self._timeouts.resolve):
                addresses = await self._resolver(host, ALLOWED_PORT)
        except (OSError, ValueError, TimeoutError):
            raise Rejected(HTTPStatus.BAD_GATEWAY, RESOLVE_FAILED) from None
        if not addresses:
            raise Rejected(HTTPStatus.BAD_GATEWAY, RESOLVE_FAILED)
        return addresses
