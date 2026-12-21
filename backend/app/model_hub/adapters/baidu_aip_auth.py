"""百度智能云 AIP 鉴权：API Key + Secret Key 换 access_token（官方约定令牌 30 天有效）。

令牌复用 OAuth2TokenCache 的进程内缓存与 Redis 缓存（Redis 里按信封加密存放）。
换令牌时 SK 在查询参数里，调接口时 access_token 也在查询参数里，所以：
- 这两个值只经 params 交给 httpx，不拼进任何字符串，报错只写 HTTP 状态和错误类别，
  并截断异常链（httpx 异常带着请求对象）；
- httpx 在 INFO 级别会打印完整请求 URL（worker 没有统一压低第三方日志级别时会落盘），
  这里给 httpx 的 logger 挂一个过滤器，进日志前把这些参数的值抹掉；
  AK（client_id）同样不进日志；结果下载地址是带 authorization 签名的预签名 URL，一并抹掉。

官方说明：https://ai.baidu.com/ai-doc/REFERENCE/Ck3dwjhhu
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any
from urllib.parse import urlparse

import httpx

from app.core.http_safety import HostResolver, IPNetwork, SafeHttpClient
from app.core.utils.json_util import loads
from app.model_hub.adapters.auth import OAuth2TokenCache
from app.model_hub.domain.exceptions import ModelCredentialError, ModelUpstreamUnavailableError

__all__ = [
    "BAIDU_AIP_OAUTH_URL",
    "AipTokenOptions",
    "QuerySecretLogFilter",
    "acquire_baidu_aip_token",
    "discard_baidu_aip_token",
    "install_query_secret_log_filter",
    "parse_baidu_aip_secret",
    "scrub_query_secrets",
]

logger = logging.getLogger("app.model_hub.baidu_aip")

BAIDU_AIP_OAUTH_URL = "https://aip.baidubce.com/oauth/2.0/token"
_EXCHANGE_TIMEOUT_SECONDS = 10.0
_MAX_RESPONSE_BYTES = 1024 * 1024
_DEFAULT_LIFETIME_SECONDS = 30 * 24 * 3600
# 用到九成就换新，避开到期边缘被上游判 111（令牌过期）
_REFRESH_RATIO = 0.9
_MIN_CACHE_SECONDS = 15.0
_ERROR_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_QUERY_SECRET = re.compile(
    r"((?:access_token|client_id|client_secret|authorization)=)[^&#\s\"']+", re.IGNORECASE
)
_QUERY_SECRET_NAMES = ("access_token=", "client_id=", "client_secret=", "authorization=")
_REDACTED = "***"


@dataclass(frozen=True, slots=True)
class AipTokenOptions:
    """换令牌的出网参数，和模型端点用同一套 SSRF 约束。"""

    oauth_url: str = BAIDU_AIP_OAUTH_URL
    proxy_url: str | None = None
    allow_private: bool = False
    allowed_cidrs: Sequence[IPNetwork] | None = None
    require_explicit_cidr: bool = False
    resolver: HostResolver | None = None
    transport: httpx.AsyncBaseTransport | None = None
    http_client: httpx.AsyncClient | None = None


def scrub_query_secrets(text: str) -> str:
    """把文本里 access_token=、client_id=、client_secret=、authorization= 后面的值换成 ***。"""
    lowered = text.lower()
    if not any(name in lowered for name in _QUERY_SECRET_NAMES):
        return text
    return _QUERY_SECRET.sub(rf"\g<1>{_REDACTED}", text)


class QuerySecretLogFilter(logging.Filter):
    """httpx 的 INFO 日志 'HTTP Request: POST <url> ...' 会带出查询串，进日志前抹掉密钥参数。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = scrub_query_secrets(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_scrub_arg(arg) for arg in record.args)
        return True


def _scrub_arg(arg: object) -> object:
    if isinstance(arg, int | float):
        return arg
    text = str(arg)
    scrubbed = scrub_query_secrets(text)
    return arg if scrubbed == text else scrubbed


def install_query_secret_log_filter(logger_name: str = "httpx") -> None:
    """幂等：同一个 logger 只挂一次。"""
    target = logging.getLogger(logger_name)
    if not any(isinstance(item, QuerySecretLogFilter) for item in target.filters):
        target.addFilter(QuerySecretLogFilter())


def parse_baidu_aip_secret(raw_secret: str) -> tuple[str, str]:
    """凭据是 JSON {"api_key", "secret_key"}。报错信息与异常链里都不带凭据内容。"""
    try:
        cfg = loads(raw_secret.strip())
    except Exception:
        cfg = None
    if not isinstance(cfg, dict):
        raise ModelCredentialError("百度 AIP 凭据必须是包含 api_key、secret_key 的 JSON 对象")
    api_key = str(cfg.get("api_key") or "").strip()
    secret_key = str(cfg.get("secret_key") or "").strip()
    if not api_key or not secret_key:
        raise ModelCredentialError("百度 AIP 凭据缺少 api_key 或 secret_key")
    return api_key, secret_key


def _cache_key(oauth_url: str, api_key: str, secret_key: str) -> str:
    # 摘要里带上 SK：轮换 SK 后不再命中旧令牌；缓存键本身不含明文
    material = f"baidu_aip:{oauth_url.strip()}:{api_key}:{secret_key}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _token_from_response(resp: httpx.Response) -> tuple[str, float]:
    if resp.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
        raise ModelUpstreamUnavailableError(f"百度 AIP 令牌接口异常 (HTTP {resp.status_code})")
    try:
        data = loads(resp.content)
    except Exception:
        data = None
    payload: dict[str, Any] = data if isinstance(data, dict) else {}
    token = str(payload.get("access_token") or "").strip()
    if resp.status_code >= HTTPStatus.BAD_REQUEST or not token:
        # 只回显错误类别（如 invalid_client）；error_description 不回显
        raw_error = str(payload.get("error") or "")
        reason = raw_error if _ERROR_NAME.match(raw_error) else "no_access_token"
        logger.warning(
            "Baidu AIP token exchange failed status=%s error=%s", resp.status_code, reason
        )
        raise ModelCredentialError(f"百度 AIP 令牌换取失败 (HTTP {resp.status_code}, {reason})")
    try:
        lifetime = float(payload.get("expires_in") or _DEFAULT_LIFETIME_SECONDS)
    except (TypeError, ValueError):
        lifetime = float(_DEFAULT_LIFETIME_SECONDS)
    return token, max(_MIN_CACHE_SECONDS, lifetime * _REFRESH_RATIO)


async def _exchange_token(
    api_key: str,
    secret_key: str,
    options: AipTokenOptions,
) -> tuple[str, float]:
    oauth_url = options.oauth_url.strip()
    host = (urlparse(oauth_url).hostname or "").lower().rstrip(".")
    params = {"grant_type": "client_credentials", "client_id": api_key, "client_secret": secret_key}
    try:
        async with SafeHttpClient(
            proxy_url=options.proxy_url,
            allow_private=options.allow_private,
            allowed_domains=(host,),
            allowed_cidrs=options.allowed_cidrs,
            require_explicit_cidr=options.require_explicit_cidr,
            timeout_seconds=_EXCHANGE_TIMEOUT_SECONDS,
            max_response_bytes=_MAX_RESPONSE_BYTES,
            resolver=options.resolver,
            transport=options.transport,
            http_client=options.http_client,
        ) as client:
            # 官方要求参数放查询串、请求体为空
            resp = await client.request(
                "POST",
                oauth_url,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                params=params,
                content=b"",
            )
    except Exception as exc:
        # 执行内核只认 ModelGatewayError；httpx 异常的请求对象带着 SK，from None 截断异常链
        raise ModelUpstreamUnavailableError(
            f"百度 AIP 令牌接口不可达: {type(exc).__name__}"
        ) from None
    return _token_from_response(resp)


async def acquire_baidu_aip_token(
    cache: OAuth2TokenCache,
    raw_secret: str,
    options: AipTokenOptions,
) -> str:
    """取 access_token：缓存命中直接返回，否则换新并写回进程内与 Redis 缓存。"""
    api_key, secret_key = parse_baidu_aip_secret(raw_secret)
    return await cache.resolve_cached(
        _cache_key(options.oauth_url, api_key, secret_key),
        lambda: _exchange_token(api_key, secret_key, options),
    )


async def discard_baidu_aip_token(
    cache: OAuth2TokenCache,
    raw_secret: str,
    rejected_token: str,
    options: AipTokenOptions,
) -> None:
    """上游返回 110/111（令牌失效、过期）时清掉这份令牌，下次 acquire 重新换。"""
    api_key, secret_key = parse_baidu_aip_secret(raw_secret)
    await cache.discard(_cache_key(options.oauth_url, api_key, secret_key), rejected_token)


install_query_secret_log_filter()
