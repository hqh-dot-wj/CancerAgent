"""自建推理节点的手动健康检查（docs/design/model-hub-v2.md 第 6.4 节）。

向 {base_url}/models 发一次 GET，走 SafeHttpClient 和自建网段白名单；带上这个供应商的静态
鉴权头（vLLM 等开了 --api-key 时 /models 也要鉴权）。只返回结果，状态怎么变由调用方决定。
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus

import httpx

from app.core.crypto import EnvelopeCipher
from app.core.errors import AppError
from app.core.http_safety import HostResolver, IPNetwork, SafeHttpClient
from app.core.utils.json_util import loads
from app.model_hub.adapters.auth import build_static_auth_headers
from app.model_hub.credential_checks import pick_probe_credential
from app.model_hub.domain import HostingType
from app.model_hub.domain.ports import EndpointHealth
from app.model_hub.domain.snapshots import EndpointSnapshot, ProviderSnapshot
from app.model_hub.routing import extract_self_hosted_allowed_hosts

__all__ = ["HealthCheckOptions", "HealthResult", "check_endpoint_health"]

_TIMEOUT_SECONDS = 5.0
_MAX_RESPONSE_BYTES = 1024 * 1024
_MS_PER_SECOND = 1000.0
_LATENCY_DIGITS = 2


@dataclass(frozen=True, slots=True)
class HealthCheckOptions:
    """出网约束与模型调用一致；transport 只给测试注入假节点。"""

    allowed_cidrs: Sequence[IPNetwork] | None = None
    require_explicit_cidr: bool = False
    resolver: HostResolver | None = None
    transport: httpx.AsyncBaseTransport | None = None


@dataclass(frozen=True, slots=True)
class HealthResult:
    ok: bool
    health: EndpointHealth


def _auth_headers(provider: ProviderSnapshot, cipher: EnvelopeCipher) -> dict[str, str]:
    """自定义请求头加上第一把可用凭据的静态鉴权头；OAuth2、签名类鉴权不在这里换令牌。"""
    custom: dict[str, str] = {}
    if provider.custom_headers_enc:
        raw = cipher.decrypt(provider.custom_headers_enc, aad=f"provider_headers:{provider.id}")
        custom = {str(name): str(value) for name, value in loads(raw).items()}
    cred = pick_probe_credential(provider)
    key = (
        cipher.decrypt(cred.secret_enc, aad=f"provider_credential:{cred.id}")
        if cred is not None
        else None
    )
    return build_static_auth_headers(provider.auth_type, key, custom)


def _client(provider: ProviderSnapshot, options: HealthCheckOptions) -> SafeHttpClient:
    is_self = provider.hosting_type == HostingType.SELF_HOSTED
    allowed_hosts = extract_self_hosted_allowed_hosts(
        provider,
        allowed_cidrs=options.allowed_cidrs,
        require_explicit_cidr=options.require_explicit_cidr,
        resolver=options.resolver,
    )
    return SafeHttpClient(
        proxy_url=None if is_self else provider.proxy_url,
        allow_private=is_self,
        allowed_domains=allowed_hosts,
        allowed_cidrs=options.allowed_cidrs,
        require_explicit_cidr=options.require_explicit_cidr,
        timeout_seconds=_TIMEOUT_SECONDS,
        max_response_bytes=_MAX_RESPONSE_BYTES,
        resolver=options.resolver,
        transport=options.transport,
    )


async def check_endpoint_health(
    provider: ProviderSnapshot,
    endpoint: EndpointSnapshot,
    cipher: EnvelopeCipher,
    options: HealthCheckOptions,
) -> HealthResult:
    """2xx 算健康；连不上、被出网规则拦下、非 2xx 都记成错误，不抛出。"""
    url = f"{endpoint.base_url.rstrip('/')}/models"
    checked_at = datetime.now(tz=UTC)
    started = time.perf_counter()
    try:
        async with _client(provider, options) as client:
            resp = await client.request("GET", url, headers=_auth_headers(provider, cipher))
    except AppError as exc:
        return HealthResult(False, EndpointHealth(None, checked_at, f"[{exc.code}] {exc.title}"))
    except httpx.HTTPError as exc:
        return HealthResult(False, EndpointHealth(None, checked_at, type(exc).__name__))
    latency_ms = round((time.perf_counter() - started) * _MS_PER_SECOND, _LATENCY_DIGITS)
    if resp.status_code >= HTTPStatus.MULTIPLE_CHOICES:
        error = f"HTTP {resp.status_code}"
        return HealthResult(False, EndpointHealth(latency_ms, checked_at, error))
    return HealthResult(True, EndpointHealth(latency_ms, checked_at, None))
