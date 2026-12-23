"""出口的地址规则（docs/design/toolhub-v1.md 5.2，归 B2）。

MCP 服务地址（注册、换连接、每次连接）和 HTTP 请求节点的地址用同一套规则，底层调 core 的
validate_and_resolve_outbound_url。B1 注册、同步时也调 check_target_url；B1 的测试连本地的假服务时，
monkeypatch 这个函数放行环回地址，不加放宽规则的设置。执行侧（service_impl）在调用时按模块属性取
这个函数，monkeypatch 对它同样生效。

- 静态规则：协议 http、https；不带用户名密码、不带片段；主机小写、punycode，非标准写法的 IP
  （2130706433、0x7f.1）直接拒绝；端口在 TOOLHUB_ALLOWED_PORTS 里；localhost、元数据主机名永远拒绝；
- 解析：IP 字面量不解析。域名在本机解析一次（最多 5 秒），解析不到就拒绝（架构文档 11.4：
  先解析域名，拒绝内网地址；core 的 send_with_safe_redirects 也要解析得到才发）。解析出的每个
  IP 都过 core 的 is_forbidden_ip（allow_private、只放行 TOOLHUB_PRIVATE_CIDRS、
  require_explicit_cidr）。直连（只限开发环境）时调用方钉住 resolved_ips 建连；
  走代理时代理建连时自己再解析、再校验一次，防 DNS 重绑定；
- 明文 http：解析出的 IP 全部落在 TOOLHUB_PRIVATE_CIDRS 里才放行；
- executor（executor-v1.md 8.2）：主机等于 EXECUTOR_BASE_URL 的主机，或者解析出的 IP 里有 executor
  的 IP，都拒绝，不论端口，TOOLHUB_PRIVATE_CIDRS 放行了它所在的网段也一样。executor 的主机名在
  本机解析（同一份缓存），解析不到时只比主机名；localhost 这类本来就拒绝，不解析；
- 缓存：同一个 (主机, 端口) 的解析结果缓存 60 秒（最多 1024 个），每次照样按当前设置重新校验 IP。
  只用于提前报错，真正拦截靠代理（直连时靠钉住的 IP）。解析失败不缓存。

源的规范化只有一套：origin_of 用 schemas/common.py 的实现（IDNA 2008，和 httpx 发请求时一致），
这里转出去给执行侧用。报错的说明不含完整地址和 IP，原因分类在 TargetNotAllowedError.reason，
记进 ap_toolhub_egress_blocked_total{reason}。
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

from app.core.config import Settings
from app.core.http_safety import (
    ALWAYS_BLOCKED_HOSTNAMES,
    ALWAYS_BLOCKED_SUFFIXES,
    SSRFBlockedError,
    validate_and_resolve_outbound_url,
)
from app.toolhub.enums import EgressScheme
from app.toolhub.schemas.common import DEFAULT_PORTS, normalize_host, origin_of

__all__ = [
    "REASON_CREDENTIAL",
    "REASON_DNS",
    "REASON_HOST",
    "REASON_IP",
    "REASON_PORT",
    "REASON_PROXY",
    "REASON_RULE",
    "REASON_SCHEME",
    "REASON_URL",
    "CheckedTarget",
    "Resolver",
    "TargetChecker",
    "TargetNotAllowedError",
    "check_target_url",
    "checked_ips",
    "default_checker",
    "is_ip_literal",
    "origin_of",
    "require_private",
    "split_target",
    "static_check",
]

logger = logging.getLogger(__name__)

RESOLVE_CACHE_SECONDS = 60.0
RESOLVE_CACHE_HOSTS = 1024
RESOLVE_TIMEOUT_SECONDS = 5.0
_LINK_LOCAL_PREFIX = "169.254."
_INTERNAL_SERVICE = "不能访问平台内部的服务"

# TargetNotAllowedError.reason 的取值（指标的标签）
REASON_URL = "url"  # 写法不合规：协议、用户名密码、片段、主机名、端口的写法
REASON_SCHEME = "scheme"  # 明文 http 的目标不全在放行的内网网段
REASON_PORT = "port"
REASON_HOST = "host"  # localhost、云元数据这类主机名
REASON_IP = "ip"  # 解析出的 IP 受限
REASON_DNS = "dns"
REASON_RULE = "rule"  # HTTP 请求节点：不在白名单里（egress_rules.py）
REASON_PROXY = "proxy"  # HTTP 请求节点：出口代理拒绝
REASON_CREDENTIAL = "credential"  # HTTP 请求节点：凭据绑定的源和地址不一致

type Resolver = Callable[[str, int], Awaitable[Sequence[str]]]


@dataclass(frozen=True, slots=True)
class CheckedTarget:
    url: str
    origin: str  # scheme://host:port，端口总是写出来
    scheme: str
    host: str  # 小写，国际化域名已转 punycode
    port: int
    resolved_ips: tuple[str, ...]  # 直连（只限开发环境）时钉住这些 IP


class TargetNotAllowedError(Exception):
    """地址不合规（协议、端口、主机、解析出的 IP）。消息是给人看的原因，不含完整地址。"""

    def __init__(self, message: str, *, reason: str = REASON_URL) -> None:
        super().__init__(message)
        self.reason = reason


async def resolve_host(host: str, port: int) -> list[str]:
    """本机 DNS 解析：去掉 IPv6 的区域 ID，去重，保持顺序。"""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = (str(sockaddr[0]).split("%", 1)[0] for *_, sockaddr in infos)
    return list(dict.fromkeys(addresses))


def _split_origin(origin: str) -> tuple[str, str, int]:
    """origin_of 的结果拆回 (scheme, host, port)；IPv6 去掉方括号。"""
    scheme, _, rest = origin.partition("://")
    host, _, port = rest.rpartition(":")
    return scheme, host.removeprefix("[").removesuffix("]"), int(port)


def split_target(url: str) -> tuple[str, str, str, int]:
    """地址的写法（协议、用户名密码、片段、主机名、端口）；返回 (origin, scheme, host, port)。"""
    try:
        origin = origin_of(url)
    except ValueError as exc:
        raise TargetNotAllowedError(str(exc), reason=REASON_URL) from exc
    if "#" in url:
        raise TargetNotAllowedError("地址不能带片段（#）", reason=REASON_URL)
    scheme, host, port = _split_origin(origin)
    return origin, scheme, host, port


def _address_key(host: str) -> str:
    """比较用的写法：IP 取标准写法并去掉 IPv4 映射，主机名原样（已规范化）。"""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(address)


@lru_cache(maxsize=8)
def _executor_endpoint(base_url: str) -> tuple[str, int] | None:
    """EXECUTOR_BASE_URL 的 (主机, 端口)，主机按 normalize_host 规范化；解析不了时为 None。"""
    parts = urlsplit(base_url.strip())
    try:
        port = parts.port or DEFAULT_PORTS.get(parts.scheme.lower(), 0)
        host = normalize_host(parts.hostname or "")
    except ValueError:
        return None
    return _address_key(host), port


def _always_blocked(host: str) -> bool:
    return host in ALWAYS_BLOCKED_HOSTNAMES or host.endswith(ALWAYS_BLOCKED_SUFFIXES)


def static_check(url: str, settings: Settings) -> tuple[str, str, str, int]:
    """不解析就能判断的规则：写法、端口、本机和元数据主机名、executor。返回同 split_target。"""
    origin, scheme, host, port = split_target(url)
    if port not in settings.toolhub_allowed_port_set():
        raise TargetNotAllowedError("端口不在允许的范围内", reason=REASON_PORT)
    if _always_blocked(host) or host.startswith(_LINK_LOCAL_PREFIX):
        raise TargetNotAllowedError("不能访问本机或云元数据地址", reason=REASON_HOST)
    executor = _executor_endpoint(settings.executor_base_url)
    if executor is not None and _address_key(host) == executor[0]:
        raise TargetNotAllowedError(_INTERNAL_SERVICE, reason=REASON_HOST)
    return origin, scheme, host, port


def is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def checked_ips(origin: str, ips: Sequence[str], settings: Settings) -> tuple[str, ...]:
    """每个 IP 过 core 的 is_forbidden_ip；返回去重、去掉 IPv4 映射后的写法。"""
    try:
        target = validate_and_resolve_outbound_url(
            f"{origin}/",
            allow_private=True,
            allowed_cidrs=settings.toolhub_private_cidr_list(),
            require_explicit_cidr=True,
            resolver=lambda _host, _port: list(ips),
        )
    except SSRFBlockedError as exc:
        raise TargetNotAllowedError(
            "地址解析到受限的 IP：环回、链路本地、云元数据，或者没有放行的内网", reason=REASON_IP
        ) from exc
    return target.resolved_ips


def require_private(ips: Sequence[str], settings: Settings) -> None:
    """明文 http：IP 全部落在放行的内网网段里。"""
    networks = settings.toolhub_private_cidr_list()
    addresses = [ipaddress.ip_address(ip) for ip in ips]
    inside = all(any(address in net for net in networks) for address in addresses)
    if not networks or not addresses or not inside:
        raise TargetNotAllowedError("明文 http 只能访问放行的内网网段", reason=REASON_SCHEME)


class TargetChecker:
    """check_target_url 的实现，带解析缓存。resolver、clock 留给测试注入。"""

    def __init__(
        self,
        *,
        resolver: Resolver | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._resolver = resolver or resolve_host
        self._clock = clock
        self._cache: OrderedDict[tuple[str, int], tuple[float, tuple[str, ...]]] = OrderedDict()

    def clear(self) -> None:
        self._cache.clear()

    def _cached(self, key: tuple[str, int]) -> tuple[str, ...] | None:
        entry = self._cache.get(key)
        if entry is None or entry[0] <= self._clock():
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        return entry[1]

    def _remember(self, key: tuple[str, int], ips: tuple[str, ...]) -> None:
        self._cache[key] = (self._clock() + RESOLVE_CACHE_SECONDS, ips)
        self._cache.move_to_end(key)
        while len(self._cache) > RESOLVE_CACHE_HOSTS:
            self._cache.popitem(last=False)

    async def addresses(self, host: str, port: int) -> tuple[str, ...]:
        """IP 字面量原样返回；域名先查缓存再解析。解析失败返回空元组。"""
        if is_ip_literal(host):
            return (host,)
        key = (host, port)
        cached = self._cached(key)
        if cached is not None:
            return cached
        try:
            async with asyncio.timeout(RESOLVE_TIMEOUT_SECONDS):
                ips = tuple(await self._resolver(host, port))
        except (OSError, TimeoutError, UnicodeError):
            logger.info("toolhub.egress.resolve_failed", extra={"host": host, "port": port})
            return ()
        if ips:
            self._remember(key, ips)
        return ips

    async def _executor_ips(self, settings: Settings) -> frozenset[str]:
        """executor 的 IP；localhost 这类本来就拒绝的不解析，解析不到时为空（只比主机名）。"""
        executor = _executor_endpoint(settings.executor_base_url)
        if executor is None or _always_blocked(executor[0]):
            return frozenset()
        return frozenset(_address_key(ip) for ip in await self.addresses(*executor))

    async def check(self, url: str, settings: Settings) -> CheckedTarget:
        origin, scheme, host, port = static_check(url, settings)
        ips = await self.addresses(host, port)
        if not ips:
            raise TargetNotAllowedError("主机名解析不到 IP", reason=REASON_DNS)
        resolved = checked_ips(origin, ips, settings)
        if not (await self._executor_ips(settings)).isdisjoint(map(_address_key, resolved)):
            raise TargetNotAllowedError(_INTERNAL_SERVICE, reason=REASON_HOST)
        if scheme == EgressScheme.HTTP.value:
            require_private(resolved, settings)
        return CheckedTarget(
            url=url.strip(),
            origin=origin,
            scheme=scheme,
            host=host,
            port=port,
            resolved_ips=resolved,
        )


_DEFAULT_CHECKER = TargetChecker()


def default_checker() -> TargetChecker:
    """进程里共用的检查器（解析缓存在它身上）。"""
    return _DEFAULT_CHECKER


async def check_target_url(url: str, settings: Settings) -> CheckedTarget:
    """按 5.2 校验并解析；同一个主机的解析结果缓存 60 秒。不通过时抛 TargetNotAllowedError。"""
    return await _DEFAULT_CHECKER.check(url, settings)
