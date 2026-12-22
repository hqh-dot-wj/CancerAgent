"""HTTP 请求节点：发布时的 check_http_target（8.5）和运行时的 http_request（5.4、8.6），归 B2。

http_request 的顺序：编码 query 得到最终地址 → 写法和路径规范化 → 一个只读会话取候选规则和凭据 →
白名单（5.3）→ 凭据（属于 ctx.agent_id，源等于 allowed_origin）→ 地址规则和解析（5.2）→ 请求头、
请求体 → 经 core 的 send_with_safe_redirects 发送（走代理时经代理；不跟随重定向；响应限 1 MiB）。
发出去的是规范化后的地址：白名单看到的路径就是服务收到的路径。

拿到响应就算成功，非 2xx 也一样；连不上、TLS 失败是 HTTP_FAILED；超时 status 为 timeout
（error_code 照样是 HTTP_FAILED，runtime 按 status 区分）。说明里不带完整地址、请求头的值和凭据。
"""

from __future__ import annotations

import asyncio
import logging
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

import httpx

from app.core.config import Settings
from app.core.crypto import CryptoError
from app.core.http_safety import (
    ResponseTooLargeError,
    SSRFBlockedError,
    build_pinned_async_client,
    send_with_safe_redirects,
)
from app.toolhub.enums import CallErrorCode, EgressScheme, ToolhubIssueCode
from app.toolhub.execution import egress
from app.toolhub.execution.egress import (
    REASON_CREDENTIAL,
    REASON_IP,
    REASON_PROXY,
    REASON_RULE,
    REASON_URL,
    CheckedTarget,
    TargetNotAllowedError,
)
from app.toolhub.execution.egress_rules import (
    candidate_hosts,
    fixed_part,
    host_matches,
    matching_rule,
    normalize_request_path,
    prefix_covered,
)
from app.toolhub.execution.http_messages import (
    HeaderError,
    final_url,
    request_headers,
    response_view,
)
from app.toolhub.execution.reading import ExecutionBase
from app.toolhub.execution.rows import EgressRuleRow, HttpCredentialRow, canonical_agent_id
from app.toolhub.execution.secrets import (
    SecretColumn,
    decrypt_secret,
    http_credential_header,
    http_credential_secrets,
)
from app.toolhub.schemas.common import DEFAULT_PORTS
from app.toolhub.service import HttpCall, HttpCallResult, ToolCallContext

__all__ = ["HttpRunner", "TargetCheck"]

logger = logging.getLogger(__name__)

type TargetCheck = Callable[[str, Settings], Awaitable[CheckedTarget]]

_MS_PER_SECOND = 1000
_MIB = 1024 * 1024
_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_SMOKESCREEN_ERROR = "x-smokescreen-error"
_TIMEOUT_MESSAGE = "HTTP 请求超时"

Issue = ToolhubIssueCode
Code = CallErrorCode


def _size_text(limit: int) -> str:
    return f"{limit / _MIB:g} MiB" if limit >= _MIB else f"{limit} 字节"


@dataclass(frozen=True, slots=True)
class _Denied:
    """没拿到响应：error_code、说明，被地址规则拦下时的原因（记指标），是不是超时。"""

    code: str
    message: str
    reason: str | None = None
    timeout: bool = False


_TIMED_OUT = _Denied(Code.HTTP_FAILED.value, _TIMEOUT_MESSAGE, timeout=True)


def _not_allowed(message: str, reason: str) -> _Denied:
    return _Denied(Code.HTTP_TARGET_NOT_ALLOWED.value, message, reason)


@dataclass(frozen=True, slots=True)
class _Located:
    """规范化后的地址：url 是要发出去的那个。"""

    url: str
    origin: str
    scheme: str
    host: str
    port: int
    path: str


@dataclass(frozen=True, slots=True)
class _Auth:
    header: tuple[str, str]
    secrets: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Prepared:
    located: _Located
    rule: EgressRuleRow
    target: CheckedTarget
    headers: dict[str, str]
    body: bytes | None
    secrets: tuple[str, ...]


def _netloc(scheme: str, host: str, port: int) -> str:
    shown = f"[{host}]" if ":" in host else host
    return shown if DEFAULT_PORTS.get(scheme) == port else f"{shown}:{port}"


def _consistent(located: _Located) -> bool:
    """httpx 解析出来的主机、端口、路径和我们规范化的一样（防解析器之间的差异）。"""
    try:
        parsed = httpx.URL(located.url)
        host = parsed.raw_host.decode("ascii").lower()
    except (httpx.InvalidURL, UnicodeDecodeError):
        return False
    port = parsed.port or DEFAULT_PORTS.get(parsed.scheme)
    path = parsed.raw_path.split(b"?", 1)[0].decode("ascii", errors="replace")
    expected = (located.scheme, located.host, located.port, located.path)
    return (parsed.scheme, host, port, path) == expected


def _locate(url: str) -> _Located | _Denied:
    try:
        origin, scheme, host, port = egress.split_target(url)
        parts = urlsplit(url.strip())
        path = normalize_request_path(parts.path)
    except TargetNotAllowedError as exc:
        return _not_allowed(str(exc), exc.reason)
    except ValueError as exc:
        return _not_allowed(f"地址的路径不合规：{exc}", REASON_URL)
    query = f"?{parts.query}" if parts.query else ""
    sent = f"{scheme}://{_netloc(scheme, host, port)}{path}{query}"
    located = _Located(sent, origin, scheme, host, port, path)
    return located if _consistent(located) else _not_allowed("地址解析不一致", REASON_URL)


@dataclass(frozen=True, slots=True)
class _PrefixTarget:
    origin: str
    scheme: str
    host: str
    port: int
    path: str
    complete: bool  # 没有占位符，或写死的部分已经到了查询串：路径是完整的


def _prefix_target(url: str, settings: Settings) -> _PrefixTarget | None:
    """发布时只看写死的部分：协议、端口、主机名合规；IP 字面量顺带查 IP。不解析域名。"""
    fixed, complete = fixed_part(url)
    try:
        origin, scheme, host, port = egress.static_check(fixed, settings)
        if egress.is_ip_literal(host):
            ips = egress.checked_ips(origin, [host], settings)
            if scheme == EgressScheme.HTTP.value:
                egress.require_private(ips, settings)
        path = normalize_request_path(urlsplit(fixed.strip()).path)
    except (TargetNotAllowedError, ValueError):
        return None
    return _PrefixTarget(origin, scheme, host, port, path, complete=complete)


def _covers(rule: EgressRuleRow, target: _PrefixTarget) -> bool:
    same = rule.scheme == target.scheme and rule.port == target.port
    if not same or not host_matches(target.host, rule.host):
        return False
    return prefix_covered(target.path, rule.path_prefix, complete=target.complete)


class HttpRunner:
    def __init__(
        self,
        base: ExecutionBase,
        *,
        target_check: TargetCheck,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = base.settings
        self._cipher = base.cipher
        self._reader = base.reader
        self._metrics = base.metrics
        self._clock = base.clock
        self._target_check = target_check
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _verify(self) -> ssl.SSLContext | bool:
        bundle = self._settings.toolhub_ca_bundle
        if not bundle:
            return True
        context = ssl.create_default_context()
        context.load_verify_locations(cafile=bundle)
        return context

    def _http_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = build_pinned_async_client(
                proxy_url=self._settings.egress_proxy_url,
                verify=self._verify(),
                transport=self._transport,
            )
        return self._client

    # ------------------------------------------------------------ 发布时（8.5）

    async def check_target(
        self, url: str, *, agent_id: str | None, credential_id: str | None
    ) -> str | None:
        target = _prefix_target(url, self._settings)
        if target is None:
            return Issue.HTTP_TARGET_NOT_ALLOWED.value
        credential: HttpCredentialRow | None = None
        async with self._reader.read() as (_, repo):
            hosts = candidate_hosts(target.host)
            rules = await repo.load_egress_rules(target.scheme, hosts, target.port)
            if credential_id is not None and agent_id is not None:
                credential = await repo.load_http_credential(agent_id, credential_id)
        if not any(_covers(rule, target) for rule in rules):
            return Issue.HTTP_TARGET_NOT_ALLOWED.value
        if credential_id is None:
            return None
        if credential is None or credential.agent_id != canonical_agent_id(agent_id):
            return Issue.CREDENTIAL_NOT_FOUND.value
        if credential.allowed_origin != target.origin:
            return Issue.CREDENTIAL_ORIGIN_MISMATCH.value
        return None

    # ------------------------------------------------------------ 运行时（5.4）

    async def _load(
        self, located: _Located, ctx: ToolCallContext, credential_id: str | None
    ) -> tuple[list[EgressRuleRow], HttpCredentialRow | None]:
        credential: HttpCredentialRow | None = None
        async with self._reader.read() as (_, repo):
            hosts = candidate_hosts(located.host)
            rules = await repo.load_egress_rules(located.scheme, hosts, located.port)
            if credential_id is not None:
                credential = await repo.load_http_credential(ctx.agent_id, credential_id)
        return rules, credential

    def _auth(
        self, row: HttpCredentialRow | None, located: _Located, ctx: ToolCallContext
    ) -> _Auth | _Denied:
        if row is None or row.agent_id != canonical_agent_id(ctx.agent_id):
            message = "HTTP 凭据不存在或不属于这个智能体，需要重新发布"
            return _Denied(Code.REPUBLISH_REQUIRED.value, message)
        if row.allowed_origin != located.origin:
            return _not_allowed("HTTP 凭据只能用于它绑定的源", REASON_CREDENTIAL)
        try:
            secret = decrypt_secret(
                self._cipher, SecretColumn.HTTP_CREDENTIAL, row.id, row.secret_enc
            )
            header = http_credential_header(row.kind, row.header_name, secret)
            secrets = http_credential_secrets(row.kind, secret)
        except CryptoError:
            logger.error("toolhub.http.credential_undecryptable", extra={"credential_id": row.id})
            return _Denied(Code.HTTP_FAILED.value, "HTTP 凭据无法解密，请重新填写")
        except (ValueError, KeyError):
            return _Denied(Code.HTTP_FAILED.value, "HTTP 凭据的格式不对，请重新填写")
        return _Auth(header, secrets)

    async def _route(
        self, call: HttpCall, ctx: ToolCallContext
    ) -> tuple[_Located, EgressRuleRow, _Auth | None] | _Denied:
        """地址、白名单、凭据（5.4 第 1、2 步，不含解析）。"""
        if call.method not in _METHODS:
            return _Denied(Code.HTTP_FAILED.value, "不支持的请求方法")
        located = _locate(final_url(call.url, call.query))
        if isinstance(located, _Denied):
            return located
        rules, row = await self._load(located, ctx, call.credential_id)
        rule = matching_rule(rules, (located.scheme, located.host, located.port), located.path)
        if rule is None:
            return _not_allowed("地址不在 HTTP 请求的白名单里", REASON_RULE)
        auth = None if call.credential_id is None else self._auth(row, located, ctx)
        if isinstance(auth, _Denied):
            return auth
        return located, rule, auth

    async def _prepare(self, call: HttpCall, ctx: ToolCallContext) -> _Prepared | _Denied:
        routed = await self._route(call, ctx)
        if isinstance(routed, _Denied):
            return routed
        located, rule, auth = routed
        try:
            target = await self._target_check(located.url, self._settings)
            headers = request_headers(
                call,
                credential=auth.header if auth is not None else None,
                idempotency_key=ctx.idempotency_key,
                version=self._settings.app_version,
            )
        except TargetNotAllowedError as exc:
            return _not_allowed(str(exc), exc.reason)
        except HeaderError as exc:
            return _Denied(Code.HTTP_FAILED.value, str(exc))
        body = call.body if call.body_kind != "none" else None
        limit = self._settings.toolhub_http_max_request_bytes
        if body is not None and len(body) > limit:
            return _Denied(Code.HTTP_FAILED.value, f"请求体超过 {_size_text(limit)}")
        secrets = auth.secrets if auth is not None else ()
        return _Prepared(located, rule, target, headers, body, secrets)

    def _elapsed(self, started: float) -> int:
        return max(0, int((self._clock() - started) * _MS_PER_SECOND))

    def _failed(
        self, denied: _Denied, started: float, rule: EgressRuleRow | None
    ) -> HttpCallResult:
        if denied.reason is not None:
            self._metrics.egress_blocked(denied.reason)
        status: Literal["failed", "timeout"] = "timeout" if denied.timeout else "failed"
        self._metrics.http_call(rule.id if rule else None, status, None)
        return HttpCallResult(
            status=status,
            status_code=None,
            headers={},
            body="",
            json=None,
            error_code=denied.code,
            error_message=denied.message,
            elapsed_ms=self._elapsed(started),
        )

    async def _exchange(self, prepared: _Prepared, method: str, seconds: float) -> httpx.Response:
        resolved = list(prepared.target.resolved_ips)
        async with asyncio.timeout(seconds):
            return await send_with_safe_redirects(
                self._http_client(),
                method,
                prepared.located.url,
                allow_private=True,
                allowed_cidrs=self._settings.toolhub_private_cidr_list(),
                require_explicit_cidr=True,
                resolver=lambda _host, _port: resolved,
                headers=prepared.headers,
                content=prepared.body,
                max_redirects=0,
                max_response_bytes=self._settings.toolhub_http_max_response_bytes,
                request_timeout=httpx.Timeout(seconds),
                follow_redirects=False,
            )

    def _send_failure(self, exc: Exception, prepared: _Prepared) -> _Denied:
        if isinstance(exc, ResponseTooLargeError):
            limit = _size_text(self._settings.toolhub_http_max_response_bytes)
            return _Denied(Code.HTTP_FAILED.value, f"响应超过 {limit}")
        if isinstance(exc, SSRFBlockedError):
            return _not_allowed("地址解析到受限的 IP", REASON_IP)
        if isinstance(exc, httpx.ProxyError):
            return _not_allowed("出口代理拒绝了这个地址", REASON_PROXY)
        logger.info(
            "toolhub.http.failed",
            extra={"origin": prepared.located.origin, "error": type(exc).__name__},
        )
        return _Denied(Code.HTTP_FAILED.value, "连不上目标服务，或者 TLS 握手失败")

    async def _send(
        self, prepared: _Prepared, call: HttpCall, deadline: float
    ) -> httpx.Response | _Denied:
        seconds = min(call.timeout_ms / _MS_PER_SECOND, deadline - self._clock())
        if seconds <= 0:
            return _TIMED_OUT
        try:
            response = await self._exchange(prepared, call.method, seconds)
        except (TimeoutError, httpx.TimeoutException):
            return _TIMED_OUT
        except (ResponseTooLargeError, SSRFBlockedError, httpx.HTTPError, UnicodeError) as exc:
            return self._send_failure(exc, prepared)
        if self._settings.egress_proxy_url and _SMOKESCREEN_ERROR in response.headers:
            return _not_allowed("出口代理拒绝了这个地址", REASON_PROXY)
        return response

    async def request(self, call: HttpCall, ctx: ToolCallContext) -> HttpCallResult:
        started = self._clock()
        prepared = await self._prepare(call, ctx)
        if isinstance(prepared, _Denied):
            return self._failed(prepared, started, None)
        response = await self._send(prepared, call, ctx.deadline)
        if isinstance(response, _Denied):
            return self._failed(response, started, prepared.rule)
        view = response_view(response, prepared.secrets)
        self._metrics.http_call(prepared.rule.id, "succeeded", response.status_code)
        return HttpCallResult(
            status="succeeded",
            status_code=response.status_code,
            headers=view.headers,
            body=view.body,
            json=view.json,
            error_code=None,
            error_message=None,
            elapsed_ms=self._elapsed(started),
        )
