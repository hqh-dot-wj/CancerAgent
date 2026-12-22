"""SSRF 防护校验、DNS 钉扎防重绑定、逐跳安全重定向与受控外网 HTTP 客户端。

对齐 docs/architecture.md 第 11.4 & 12.1 节，并阻断自建/公有云模式下全部已知 SSRF 链条：
- 仅允许 http/https 协议，拒绝 file://、gopher:// 等非 HTTP 协议与内嵌认证信息 URL；
- 无论公有云还是自建集群（allow_private=True），始终强制解析域名并校验全部 IPv4/IPv6 地址，
  永久封禁环回（127.0.0.0/8, ::1）、链路本地与云元数据（169.254.0.0/16, fe80::/10,
  100.100.100.200, fd00:ec2::254）、组播、保留、未指定及 IPv4-mapped IPv6 地址；
- 自建模式私网地址受控于白名单（SELF_HOSTED_ALLOWED_CIDRS），生产未配置时默认拒绝私网；
- 通过 PinnedIPNetworkBackend 在建连层钉扎已校验 IP，消除检查后二次 DNS 解析带来的 DNS Rebinding；
- 关闭自动重定向，逐跳校验目标并阻断 HTTPS->HTTP 降级，跨域重定向自动剥离认证请求头；
- 响应体采用流式读取并实时强制截断超限响应，防止大包打爆内存。
"""

from __future__ import annotations

import contextlib
import ipaddress
import socket
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

import httpcore
import httpx

from app.core.errors import AppError

ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})

# 平台唯一权威云元数据与高危本地主机清单（全仓统一复用，严禁各模块重复定义）
CLOUD_METADATA_HOSTS = frozenset(
    {
        "169.254.169.254",
        "100.100.100.200",
        "fd00:ec2::254",
        "metadata.google.internal",
        "metadata.azure.internal",
        "metadata",
    }
)
ALWAYS_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        *CLOUD_METADATA_HOSTS,
    }
)
ALWAYS_BLOCKED_SUFFIXES = (".localhost",)
PUBLIC_ONLY_BLOCKED_SUFFIXES = (".local", ".internal")

# 兼容旧符号导出
BLOCKED_HOSTNAMES = ALWAYS_BLOCKED_HOSTNAMES
BLOCKED_SUFFIXES = (".local", ".internal", ".localhost")

CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
ALIYUN_METADATA_IP = ipaddress.ip_address("100.100.100.200")
AWS_IPV6_METADATA_IP = ipaddress.ip_address("fd00:ec2::254")

_SENSITIVE_REDIRECT_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api-key",
        "x-goog-api-key",
        "cookie",
        "set-cookie",
    }
)

# aiter_bytes 读出的已是解压后的内容，这几个头描述的是原始编码后的响应体。
# 重建响应时必须去掉，否则 httpx 会对已解压的内容再解一次压而报错
_DECODED_BODY_STALE_HEADERS = frozenset({"content-encoding", "content-length", "transfer-encoding"})

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
HostResolver = Callable[[str, int], Sequence[str]]

# 请求协程级 DNS 钉扎映射：(normalized_host, port) -> tuple of validated IP strings
_PINNED_HOST_IPS: ContextVar[dict[tuple[str, int], tuple[str, ...]] | None] = ContextVar(
    "pinned_host_ips",
    default=None,
)


class SSRFBlockedError(AppError):
    """目标 URL 触发 SSRF 防护拦截时抛出的 RFC 9457 异常。"""

    def __init__(self, detail: str) -> None:
        super().__init__(
            status_code=400,
            code="SSRF_BLOCKED",
            title="外部地址未通过安全校验",
            detail=detail,
            error_type="https://agent-platform.internal/problems/ssrf-blocked",
        )


class ResponseTooLargeError(AppError):
    """上游响应体在流式读取阶段超过最大字节限制时抛出的异常。"""

    def __init__(self, actual_bytes: int, max_bytes: int) -> None:
        super().__init__(
            status_code=502,
            code="UPSTREAM_RESPONSE_TOO_LARGE",
            title="上游响应体超过平台上限",
            detail=f"响应体 {actual_bytes}B 超过上限 {max_bytes}B",
            error_type="https://agent-platform.internal/problems/upstream-error",
        )
        self.actual_bytes = actual_bytes
        self.max_bytes = max_bytes


@dataclass(frozen=True, slots=True)
class ValidatedOutboundTarget:
    """经过完整 URL 语义、域名与解析 IP 校验后的目标地址与钉扎 IP 列表。"""

    url: str
    scheme: str
    host: str
    port: int
    resolved_ips: tuple[str, ...]


def _unwrap_ip(ip: IPAddress) -> IPAddress:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def is_always_forbidden_ip(ip: IPAddress) -> bool:
    """任何模式（含自建模式）都绝对禁止的危险地址：环回、链路本地、云元数据、组播、保留与未指定。"""
    ip = _unwrap_ip(ip)
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return True
    return ip in {ALIYUN_METADATA_IP, AWS_IPV6_METADATA_IP}


def is_forbidden_ip(
    ip: IPAddress,
    *,
    allow_private: bool = False,
    allowed_cidrs: Sequence[IPNetwork] | None = None,
    require_explicit_cidr: bool = False,
) -> bool:
    """判断 IP 是否禁止访问（自建模式允许私网时亦强制封禁环回/元数据并校核允许网段）。"""
    ip = _unwrap_ip(ip)
    if is_always_forbidden_ip(ip):
        return True

    is_non_public = ip.is_private or (isinstance(ip, ipaddress.IPv4Address) and ip in CGNAT_NETWORK)
    if not is_non_public:
        return False

    if not allow_private:
        return True

    if allowed_cidrs is not None and len(allowed_cidrs) > 0:
        return not any(ip in net for net in allowed_cidrs)

    if require_explicit_cidr:
        return True

    # 自建模式未显式限制 CIDR（非 prod 开发/测试）时，仍禁止 CGNAT（100.64.0.0/10）
    return isinstance(ip, ipaddress.IPv4Address) and ip in CGNAT_NETWORK


def _default_resolve_host(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"无法解析目标域名: {host}") from exc

    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            addr_raw = str(sockaddr[0]).split("%", 1)[0]
            if addr_raw not in ips:
                ips.append(addr_raw)
    if not ips:
        raise SSRFBlockedError(f"目标域名未返回可用 IP 地址: {host}")
    return ips


def _validate_hostname_rules(host: str, *, allow_private: bool) -> None:
    if host in ALWAYS_BLOCKED_HOSTNAMES or host.endswith(ALWAYS_BLOCKED_SUFFIXES):
        raise SSRFBlockedError(f"禁止访问云元数据或本地环回主机名: {host}")
    if host.startswith("169.254."):
        raise SSRFBlockedError(f"禁止访问链路本地或云元数据网段: {host}")
    if not allow_private and host.endswith(PUBLIC_ONLY_BLOCKED_SUFFIXES):
        raise SSRFBlockedError(f"禁止访问本地或内网保留主机名: {host}")


def validate_and_resolve_outbound_url(
    url: str,
    *,
    allow_private: bool = False,
    allowed_domains: Sequence[str] | None = None,
    allowed_cidrs: Sequence[IPNetwork] | None = None,
    require_explicit_cidr: bool = False,
    resolver: HostResolver | None = None,
) -> ValidatedOutboundTarget:
    """全面校验出网 URL 合法性并解析全部 IP，返回带钉扎 IP 的强类型目标对象。"""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise SSRFBlockedError(f"不允许的协议类型: {parsed.scheme or '<empty>'}")

    if parsed.username or parsed.password:
        raise SSRFBlockedError("禁止在外部 URL 中携带内嵌认证信息")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise SSRFBlockedError("URL 缺少有效主机名")

    if allowed_domains is not None:
        normalized_allow = {d.strip().lower().rstrip(".") for d in allowed_domains if d.strip()}
        if host not in normalized_allow:
            raise SSRFBlockedError(f"目标域名不在白名单内: {host}")

    _validate_hostname_rules(host, allow_private=allow_private)

    port = parsed.port or (443 if scheme == "https" else 80)

    # 如果主机名本身是 IP 字面量（或带区域 ID 的 IPv6），直接校验；否则解析全部 DNS 记录逐一校验
    host_no_zone = host.split("%", 1)[0]
    try:
        literal_ip = ipaddress.ip_address(host_no_zone)
        ip_candidates = [literal_ip]
    except ValueError:
        resolve_fn = resolver or _default_resolve_host
        raw_ips = resolve_fn(host, port)
        ip_candidates = []
        for addr in raw_ips:
            clean_addr = str(addr).strip().split("%", 1)[0]
            try:
                ip_candidates.append(ipaddress.ip_address(clean_addr))
            except ValueError as exc:
                raise SSRFBlockedError(f"域名解析返回非法 IP 地址: {host} -> {addr}") from exc

    if not ip_candidates:
        raise SSRFBlockedError(f"未解析到任何 IP 地址: {host}")

    resolved_strs: list[str] = []
    for ip in ip_candidates:
        if is_forbidden_ip(
            ip,
            allow_private=allow_private,
            allowed_cidrs=allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
        ):
            raise SSRFBlockedError(f"目标地址解析到受限或禁止访问的 IP: {host} -> {ip}")
        ip_str = str(_unwrap_ip(ip))
        if ip_str not in resolved_strs:
            resolved_strs.append(ip_str)

    return ValidatedOutboundTarget(
        url=cleaned,
        scheme=scheme,
        host=host,
        port=port,
        resolved_ips=tuple(resolved_strs),
    )


def validate_outbound_url(
    url: str,
    *,
    allow_private: bool = False,
    allowed_domains: Sequence[str] | None = None,
    allowed_cidrs: Sequence[IPNetwork] | None = None,
    require_explicit_cidr: bool = False,
    resolver: HostResolver | None = None,
) -> str:
    """校验出网 URL 合法性与解析后的全部 IP 地址，通过则返回规范化后的 URL。"""
    target = validate_and_resolve_outbound_url(
        url,
        allow_private=allow_private,
        allowed_domains=allowed_domains,
        allowed_cidrs=allowed_cidrs,
        require_explicit_cidr=require_explicit_cidr,
        resolver=resolver,
    )
    return target.url


def validate_configured_endpoint_url(
    url: str,
    *,
    is_self_hosted: bool,
    allowed_cidrs: Sequence[IPNetwork] | None = None,
    require_explicit_cidr: bool = False,
    resolver: HostResolver | None = None,
) -> str:
    """后台录入阶段 URL 静态+可选解析校验（公有云禁私网，自建永远禁元数据与环回）。"""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise SSRFBlockedError(f"模型端点仅允许 http/https 协议: {parsed.scheme or '<empty>'}")
    if parsed.username or parsed.password:
        raise SSRFBlockedError("禁止在模型端点 URL 中内嵌用户名或密码")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise SSRFBlockedError("模型端点 URL 缺少有效主机名")

    _validate_hostname_rules(host, allow_private=is_self_hosted)

    host_no_zone = host.split("%", 1)[0]
    try:
        literal_ip: IPAddress | None = ipaddress.ip_address(host_no_zone)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if is_forbidden_ip(
            literal_ip,
            allow_private=is_self_hosted,
            allowed_cidrs=allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
        ):
            raise SSRFBlockedError(f"模型端点 IP 未通过安全网段校验: {host}")
    elif resolver is not None:
        validate_and_resolve_outbound_url(
            cleaned,
            allow_private=is_self_hosted,
            allowed_cidrs=allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
            resolver=resolver,
        )

    return cleaned


def validate_proxy_url(
    proxy_url: str,
    *,
    allowed_cidrs: Sequence[IPNetwork] | None = None,
    require_explicit_cidr: bool = False,
    resolver: HostResolver | None = None,
) -> str:
    """校验出口代理配置 URL（允许可控企业代理，严禁指向元数据/环回/非法协议）。"""
    cleaned = proxy_url.strip()
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise SSRFBlockedError("代理地址包含非法控制字符")

    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_PROXY_SCHEMES:
        raise SSRFBlockedError(
            f"代理地址仅支持 http/https/socks5 协议: {parsed.scheme or '<empty>'}"
        )
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise SSRFBlockedError("代理地址缺少有效主机名")

    _validate_hostname_rules(host, allow_private=True)

    host_no_zone = host.split("%", 1)[0]
    try:
        literal_ip: IPAddress | None = ipaddress.ip_address(host_no_zone)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if is_forbidden_ip(
            literal_ip,
            allow_private=True,
            allowed_cidrs=allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
        ):
            raise SSRFBlockedError(f"代理地址 IP 未通过安全网段校验: {host}")
    elif resolver is not None:
        default_port = 1080 if scheme.startswith("socks") else (443 if scheme == "https" else 80)
        port = parsed.port or default_port
        raw_ips = resolver(host, port)
        for addr in raw_ips:
            clean_addr = str(addr).strip().split("%", 1)[0]
            ip = ipaddress.ip_address(clean_addr)
            if is_forbidden_ip(
                ip,
                allow_private=True,
                allowed_cidrs=allowed_cidrs,
                require_explicit_cidr=require_explicit_cidr,
            ):
                raise SSRFBlockedError(f"代理域名解析到禁止访问的 IP: {host} -> {ip}")

    return cleaned


def redact_proxy_url(proxy_url: str | None) -> str | None:
    """对出参中的 proxy_url 脱敏去除潜在内嵌账密，避免凭据经列表接口泄露。"""
    if not proxy_url:
        return proxy_url
    parsed = urlparse(proxy_url)
    if not parsed.username and not parsed.password:
        return proxy_url
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"***@{host}"
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"
    return urlunparse(
        (parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment)
    )


@contextlib.contextmanager
def pinned_dns_context(
    target: ValidatedOutboundTarget,
) -> Iterator[None]:
    """在当前异步上下文中将目标主机的 TCP 建连 IP 钉扎为已通过安全校验的地址。"""
    prev = _PINNED_HOST_IPS.get()
    merged = dict(prev) if prev else {}
    merged[(target.host, target.port)] = target.resolved_ips
    token = _PINNED_HOST_IPS.set(merged)
    try:
        yield
    finally:
        _PINNED_HOST_IPS.reset(token)


class PinnedIPNetworkBackend(httpcore.AsyncNetworkBackend):
    """在 httpcore 建连层使用 ContextVar 中已校验 IP 建连，防止 DNS 重绑定（TOCTOU）。"""

    def __init__(self, inner: httpcore.AsyncNetworkBackend | None = None) -> None:
        self._inner = inner or httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        pinned_map = _PINNED_HOST_IPS.get()
        normalized = host.strip().lower().rstrip(".")
        candidates = pinned_map.get((normalized, port)) if pinned_map else None
        if not candidates:
            return await self._inner.connect_tcp(
                host,
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

        for idx, ip_str in enumerate(candidates):
            try:
                return await self._inner.connect_tcp(
                    ip_str,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception:
                if idx + 1 >= len(candidates):
                    raise
        raise RuntimeError("No candidate IP resolved for connection")

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        return await self._inner.connect_unix_socket(
            path,
            timeout=timeout,
            socket_options=socket_options,
        )

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class PinnedAsyncHTTPTransport(httpx.AsyncHTTPTransport):
    """注入 PinnedIPNetworkBackend 的直连异步传输层（保持完整 TLS SNI 与 HTTP Host 校验）。"""

    def __init__(
        self,
        *,
        verify: Any = True,
        limits: httpx.Limits | None = None,
        http2: bool = False,
    ) -> None:
        resolved_limits = limits or httpx.Limits(max_connections=100, max_keepalive_connections=20)
        super().__init__(verify=verify, limits=resolved_limits, http2=http2, trust_env=False)
        if isinstance(self._pool, httpcore.AsyncConnectionPool):
            self._pool._network_backend = PinnedIPNetworkBackend(self._pool._network_backend)


def build_pinned_async_client(
    *,
    proxy_url: str | None = None,
    verify: Any = True,
    timeout: httpx.Timeout | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    limits: httpx.Limits | None = None,
) -> httpx.AsyncClient:
    """构造带 DNS 钉扎直连防护（或受控代理）的 httpx.AsyncClient。"""
    resolved_limits = limits or httpx.Limits(max_connections=100, max_keepalive_connections=20)
    resolved_timeout = timeout or httpx.Timeout(30.0, connect=5.0)
    if transport is not None:
        return httpx.AsyncClient(
            verify=verify,
            timeout=resolved_timeout,
            follow_redirects=False,
            transport=transport,
            trust_env=False,
        )
    if proxy_url is not None:
        return httpx.AsyncClient(
            proxy=proxy_url,
            verify=verify,
            timeout=resolved_timeout,
            follow_redirects=False,
            limits=resolved_limits,
            trust_env=False,
        )
    return httpx.AsyncClient(
        verify=verify,
        timeout=resolved_timeout,
        follow_redirects=False,
        transport=PinnedAsyncHTTPTransport(verify=verify, limits=resolved_limits),
        trust_env=False,
    )


def _origin_key(url: str) -> tuple[str, str, int]:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    port = parsed.port or (443 if scheme == "https" else 80)
    return scheme, host, port


def strip_sensitive_headers_on_redirect(
    headers: Mapping[str, str] | None,
    current_url: str,
    next_url: str,
) -> dict[str, str]:
    """跨域或跨协议重定向时剥离 Authorization/API Key/Cookie 等敏感凭证头，并禁止降级跳转。"""
    cur_scheme, cur_host, cur_port = _origin_key(current_url)
    nxt_scheme, nxt_host, nxt_port = _origin_key(next_url)

    if cur_scheme == "https" and nxt_scheme == "http":
        raise SSRFBlockedError("禁止从 HTTPS 重定向降级到明文 HTTP")

    copied = dict(headers or {})
    if (cur_scheme, cur_host, cur_port) != (nxt_scheme, nxt_host, nxt_port):
        return {k: v for k, v in copied.items() if k.lower() not in _SENSITIVE_REDIRECT_HEADERS}
    return copied


async def read_response_bounded(
    resp: httpx.Response,
    *,
    max_response_bytes: int,
) -> httpx.Response:
    """边读边计流式读取响应体，一旦超出上限立即中断读取并抛出 ResponseTooLargeError。"""
    cl_header = resp.headers.get("content-length")
    if cl_header:
        with contextlib.suppress(ValueError):
            declared_len = int(cl_header.strip())
            if declared_len > max_response_bytes:
                raise ResponseTooLargeError(declared_len, max_response_bytes)

    buf = bytearray()
    async for chunk in resp.aiter_bytes():
        if not chunk:
            continue
        if len(buf) + len(chunk) > max_response_bytes:
            raise ResponseTooLargeError(len(buf) + len(chunk), max_response_bytes)
        buf.extend(chunk)

    headers = [
        (name, value)
        for name, value in resp.headers.multi_items()
        if name.lower() not in _DECODED_BODY_STALE_HEADERS
    ]
    return httpx.Response(
        status_code=resp.status_code,
        headers=headers,
        content=bytes(buf),
        request=resp.request,
    )


async def send_with_safe_redirects(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    allow_private: bool = False,
    allowed_domains: Sequence[str] | None = None,
    allowed_cidrs: Sequence[IPNetwork] | None = None,
    require_explicit_cidr: bool = False,
    resolver: HostResolver | None = None,
    headers: Mapping[str, str] | None = None,
    params: Mapping[str, str] | None = None,
    json: object | None = None,
    content: bytes | str | None = None,
    max_redirects: int = 5,
    max_response_bytes: int = 10 * 1024 * 1024,
    request_timeout: httpx.Timeout | float | None = None,
    follow_redirects: bool = True,
) -> httpx.Response:
    """统一执行 SSRF 校验、DNS 钉扎建连、受控逐跳重定向、跨域剥头与流式限长读取。

    follow_redirects=False 时不跟随重定向，3xx 和其他响应一样限长读取后原样返回（HTTP 请求节点用）。
    """
    target = validate_and_resolve_outbound_url(
        url,
        allow_private=allow_private,
        allowed_domains=allowed_domains,
        allowed_cidrs=allowed_cidrs,
        require_explicit_cidr=require_explicit_cidr,
        resolver=resolver,
    )
    current_url = target.url
    current_method = method.upper()
    current_headers = dict(headers or {})
    current_params = dict(params) if params is not None else None
    current_json = json
    current_content = content

    for _ in range(max_redirects + 1):
        stream_kwargs: dict[str, Any] = {
            "headers": current_headers,
            "params": current_params,
            "json": current_json,
            "content": current_content,
        }
        if request_timeout is not None:
            stream_kwargs["timeout"] = request_timeout

        with pinned_dns_context(target):
            async with client.stream(current_method, current_url, **stream_kwargs) as resp:
                if not follow_redirects or resp.status_code not in {301, 302, 303, 307, 308}:
                    return await read_response_bounded(
                        resp,
                        max_response_bytes=max_response_bytes,
                    )

                location = resp.headers.get("location")
                if not location:
                    return await read_response_bounded(
                        resp,
                        max_response_bytes=max_response_bytes,
                    )

        next_url = urljoin(current_url, location)
        current_headers = strip_sensitive_headers_on_redirect(
            current_headers,
            current_url,
            next_url,
        )
        target = validate_and_resolve_outbound_url(
            next_url,
            allow_private=allow_private,
            allowed_domains=allowed_domains,
            allowed_cidrs=allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
            resolver=resolver,
        )
        current_url = target.url
        if resp.status_code == 303 or (resp.status_code in {301, 302} and current_method == "POST"):
            current_method = "GET"
            current_json = None
            current_content = None
        current_params = None

    raise SSRFBlockedError(f"重定向次数超过上限（{max_redirects}）")


class SafeHttpClient:
    """带 SSRF 校验、DNS 钉扎、受控重定向、流式限长与出口代理支持的异步 HTTP 客户端。"""

    def __init__(
        self,
        *,
        proxy_url: str | None = None,
        allow_private: bool = False,
        allowed_domains: Sequence[str] | None = None,
        allowed_cidrs: Sequence[IPNetwork] | None = None,
        require_explicit_cidr: bool = False,
        timeout_seconds: float = 30.0,
        max_redirects: int = 5,
        max_response_bytes: int = 10 * 1024 * 1024,
        resolver: HostResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._allow_private = allow_private
        self._allowed_domains = tuple(allowed_domains) if allowed_domains is not None else None
        self._allowed_cidrs = tuple(allowed_cidrs) if allowed_cidrs is not None else None
        self._require_explicit_cidr = require_explicit_cidr
        self._max_redirects = max_redirects
        self._max_response_bytes = max_response_bytes
        self._resolver = resolver
        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            self._client = build_pinned_async_client(
                proxy_url=proxy_url,
                timeout=httpx.Timeout(timeout_seconds),
                transport=transport,
            )
            self._owns_client = True

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        json: object | None = None,
        content: bytes | str | None = None,
    ) -> httpx.Response:
        return await send_with_safe_redirects(
            self._client,
            method,
            url,
            allow_private=self._allow_private,
            allowed_domains=self._allowed_domains,
            allowed_cidrs=self._allowed_cidrs,
            require_explicit_cidr=self._require_explicit_cidr,
            resolver=self._resolver,
            headers=headers,
            params=params,
            json=json,
            content=content,
            max_redirects=self._max_redirects,
            max_response_bytes=self._max_response_bytes,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> SafeHttpClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()
