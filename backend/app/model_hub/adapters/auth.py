"""可插拔动态鉴权与签名器（静态 Key、AWS SigV4 请求体签名、OAuth2 短期凭证自动续期）。"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlparse

import httpx

from app.core.cache import CacheClient
from app.core.crypto import EnvelopeCipher
from app.core.http_safety import HostResolver, IPNetwork, SafeHttpClient, validate_outbound_url
from app.core.utils.json_util import loads
from app.model_hub.domain.enums import AuthType
from app.model_hub.domain.exceptions import ModelCredentialError

logger = logging.getLogger("app.model_hub.auth")


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def compute_aws_sigv4_headers(
    *,
    method: str,
    url: str,
    payload: bytes,
    access_key_id: str,
    secret_access_key: str,
    region: str,
    service: str = "bedrock",
    session_token: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, str]:
    """使用纯标准库计算 AWS Signature Version 4 动态请求签名头（适用于 AWS Bedrock 及兼容网关）。"""
    dt = (now_utc or datetime.now(tz=UTC)).astimezone(UTC)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")

    parsed = urlparse(url)
    host = parsed.netloc
    canonical_uri = quote(parsed.path or "/", safe="/-_.~")

    query_pairs = sorted(parse_qsl(parsed.query, keep_blank_values=True))
    canonical_querystring = "&".join(
        f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in query_pairs
    )

    payload_hash = hashlib.sha256(payload).hexdigest()
    headers_to_sign: dict[str, str] = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if session_token:
        headers_to_sign["x-amz-security-token"] = session_token

    sorted_keys = sorted(headers_to_sign)
    canonical_headers = "".join(f"{k}:{headers_to_sign[k].strip()}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)

    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            canonical_querystring,
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    k_date = _hmac_sha256(f"AWS4{secret_access_key}".encode(), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out_headers = {
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
    }
    if session_token:
        out_headers["x-amz-security-token"] = session_token
    return out_headers


def _parse_sigv4_secret(raw_secret: str) -> dict[str, str]:
    """解析 JSON 或 'AK:SK:region[:service]' 形式的 SigV4 密钥载荷。"""
    stripped = raw_secret.strip()
    if stripped.startswith("{"):
        try:
            obj = loads(stripped)
            if isinstance(obj, dict):
                return {str(k): str(v) for k, v in obj.items() if v is not None}
        except Exception as exc:
            raise ModelCredentialError(f"AWS SigV4 凭据 JSON 格式非法: {exc}") from exc

    parts = stripped.split(":")
    if len(parts) >= 3:
        return {
            "access_key_id": parts[0],
            "secret_access_key": parts[1],
            "region": parts[2],
            "service": parts[3] if len(parts) >= 4 else "bedrock",
        }
    raise ModelCredentialError("AWS SigV4 凭据必须包含 access_key_id、secret_access_key 与 region")


class OAuth2TokenCache:
    """管理 AK/SK 或 Client Credentials 动态短期 Token 换取与提前 60 秒自动续期。"""

    def __init__(
        self,
        *,
        cache: CacheClient | None = None,
        cipher: EnvelopeCipher | None = None,
    ) -> None:
        self._tokens: dict[str, tuple[str, float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._cache = cache
        self._cipher = cipher

    async def _read_distributed_token(self, cache_key: str) -> tuple[str, float] | None:
        if self._cache is None:
            return None
        try:
            payload = await self._cache.get(f"oauth2:{cache_key}")
        except Exception as exc:
            logger.warning("Failed to read OAuth2 token from Redis cache: %s", exc)
            return None
        if not isinstance(payload, dict):
            return None
        raw_tok = payload.get("token")
        exp_epoch = float(payload.get("exp_epoch") or 0.0)
        if not isinstance(raw_tok, str) or not raw_tok or exp_epoch <= time.time():
            return None
        if payload.get("encrypted") and self._cipher is not None:
            try:
                raw_tok = self._cipher.decrypt(raw_tok, aad=f"oauth2:{cache_key}")
            except Exception:
                return None
        ttl_remaining = max(1.0, exp_epoch - time.time())
        return raw_tok, time.monotonic() + ttl_remaining

    async def _write_distributed_token(
        self, cache_key: str, token: str, ttl_seconds: float
    ) -> None:
        if self._cache is None:
            return
        ttl_int = max(15, int(ttl_seconds))
        exp_epoch = time.time() + ttl_seconds
        stored_tok = token
        encrypted = False
        if self._cipher is not None:
            stored_tok = self._cipher.encrypt(token, aad=f"oauth2:{cache_key}")
            encrypted = True
        try:
            await self._cache.set(
                f"oauth2:{cache_key}",
                {"token": stored_tok, "encrypted": encrypted, "exp_epoch": exp_epoch},
                ttl_seconds=ttl_int,
            )
        except Exception as exc:
            logger.warning("Failed to write OAuth2 token to Redis cache: %s", exc)

    async def _lookup(self, cache_key: str) -> str | None:
        local = self._tokens.get(cache_key)
        if local is not None and local[1] > time.monotonic():
            return local[0]
        shared = await self._read_distributed_token(cache_key)
        if shared is None:
            return None
        self._tokens[cache_key] = shared
        return shared[0]

    async def resolve_cached(
        self,
        cache_key: str,
        exchange: Callable[[], Awaitable[tuple[str, float]]],
    ) -> str:
        """进程内缓存 → Redis 缓存 → 加锁换新；锁内再查一次，并发请求只换一次令牌。

        exchange 返回（令牌，缓存秒数）。cache_key 由调用方算好，不能含明文密钥。
        """
        cached = await self._lookup(cache_key)
        if cached is not None:
            return cached
        async with self._locks.setdefault(cache_key, asyncio.Lock()):
            cached = await self._lookup(cache_key)
            if cached is not None:
                return cached
            token, ttl = await exchange()
            self._tokens[cache_key] = (token, time.monotonic() + ttl)
            await self._write_distributed_token(cache_key, token, ttl)
            return token

    async def discard(self, cache_key: str, rejected_token: str) -> None:
        """上游判令牌失效时清缓存；只清与 rejected_token 相同的那份，不误删别处刚换的新令牌。"""
        local = self._tokens.get(cache_key)
        if local is not None and local[0] == rejected_token:
            self._tokens.pop(cache_key, None)
        shared = await self._read_distributed_token(cache_key)
        if self._cache is None or shared is None or shared[0] != rejected_token:
            return
        try:
            await self._cache.delete(f"oauth2:{cache_key}")
        except Exception as exc:
            logger.warning("Failed to discard OAuth2 token from Redis cache: %s", exc)

    async def get_bearer_token(
        self,
        raw_secret: str,
        *,
        allow_private: bool = False,
        allowed_hosts: tuple[str, ...] | None = None,
        allowed_cidrs: Sequence[IPNetwork] | None = None,
        require_explicit_cidr: bool = False,
        proxy_url: str | None = None,
        resolver: HostResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> str:
        _ = allowed_hosts
        try:
            cfg: dict[str, Any] = loads(raw_secret.strip())
        except Exception as exc:
            raise ModelCredentialError(
                "OAuth2 动态凭据必须是包含 token_url/client_id/client_secret 的 JSON"
            ) from exc

        token_url = str(cfg.get("token_url") or "").strip()
        client_id = str(cfg.get("client_id") or "").strip()
        client_secret = str(cfg.get("client_secret") or "").strip()
        scope = str(cfg.get("scope") or "").strip()
        if not token_url or not client_id or not client_secret:
            raise ModelCredentialError("OAuth2 凭据缺少 token_url、client_id 或 client_secret")

        # 独立严检 token_url，绝不把任意 token_host 并入模型端点白名单或跳过内网/元数据检测
        validated_url = validate_outbound_url(
            token_url,
            allow_private=allow_private,
            allowed_cidrs=allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
            resolver=resolver,
        )
        token_host = (urlparse(validated_url).hostname or "").lower().rstrip(".")

        # 键里带上 client_secret（整体求哈希，不落明文）：只换 secret 时也换键，不沿用旧令牌
        cache_key = hashlib.sha256(
            f"{validated_url}:{client_id}:{client_secret}".encode()
        ).hexdigest()
        cached = self._tokens.get(cache_key)
        if cached is not None and cached[1] > time.monotonic():
            return cached[0]

        dist_cached = await self._read_distributed_token(cache_key)
        if dist_cached is not None:
            self._tokens[cache_key] = dist_cached
            return dist_cached[0]

        lock = self._locks.setdefault(cache_key, asyncio.Lock())
        async with lock:
            cached = self._tokens.get(cache_key)
            if cached is not None and cached[1] > time.monotonic():
                return cached[0]

            dist_cached = await self._read_distributed_token(cache_key)
            if dist_cached is not None:
                self._tokens[cache_key] = dist_cached
                return dist_cached[0]

            form_data: dict[str, str] = {
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
            }
            if scope:
                form_data["scope"] = scope

            async with SafeHttpClient(
                proxy_url=proxy_url,
                allow_private=allow_private,
                allowed_domains=(token_host,) if token_host else None,
                allowed_cidrs=allowed_cidrs,
                require_explicit_cidr=require_explicit_cidr,
                timeout_seconds=10.0,
                max_response_bytes=1024 * 1024,
                resolver=resolver,
                transport=transport,
                http_client=http_client,
            ) as safe_client:
                resp = await safe_client.request(
                    "POST",
                    validated_url,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    content=urlencode(form_data).encode("utf-8"),
                )

            if resp.status_code >= 400:
                logger.warning(
                    "OAuth2 token exchange failed status=%s host=%s body_len=%d",
                    resp.status_code,
                    token_host,
                    len(resp.content),
                )
                raise ModelCredentialError(
                    f"动态 OAuth2 Token 换取失败 (HTTP {resp.status_code})",
                )

            data = loads(resp.content)
            access_token = str(data.get("access_token") or "").strip()
            if not access_token:
                raise ModelCredentialError("OAuth2 认证端点未返回有效的 access_token")

            expires_in = max(30, int(data.get("expires_in", 3600) or 3600))
            ttl = max(15.0, float(expires_in - 60))
            self._tokens[cache_key] = (access_token, time.monotonic() + ttl)
            await self._write_distributed_token(cache_key, access_token, ttl)
            return access_token


default_oauth2_token_cache = OAuth2TokenCache()


def build_static_auth_headers(
    auth_type: AuthType,
    api_key: str | None,
    custom_headers: dict[str, str],
) -> dict[str, str]:
    """构造无需请求体参与计算的静态鉴权请求头。"""
    headers: dict[str, str] = dict(custom_headers)
    key = (api_key or "").strip()

    if auth_type == AuthType.BEARER and key:
        headers["Authorization"] = f"Bearer {key}"
    elif auth_type == AuthType.X_API_KEY and key:
        headers["x-api-key"] = key
        headers.setdefault("anthropic-version", "2023-06-01")
    elif auth_type == AuthType.GOOG_API_KEY and key:
        headers["x-goog-api-key"] = key
    elif auth_type == AuthType.AZURE_API_KEY and key:
        headers["api-key"] = key
    return headers


async def resolve_dynamic_auth_headers(
    *,
    auth_type: AuthType,
    api_key: str | None,
    method: str,
    full_url: str,
    body_bytes: bytes,
    allow_private: bool = False,
    allowed_hosts: tuple[str, ...] | None = None,
    allowed_cidrs: Sequence[IPNetwork] | None = None,
    require_explicit_cidr: bool = False,
    proxy_url: str | None = None,
    resolver: HostResolver | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    http_client: httpx.AsyncClient | None = None,
    oauth_cache: OAuth2TokenCache = default_oauth2_token_cache,
) -> dict[str, str]:
    """在发请求前动态解析 OAuth2 短期 Token 或计算 AWS SigV4 请求体签名头。"""
    raw = (api_key or "").strip()
    if not raw:
        return {}

    if auth_type == AuthType.AWS_SIGV4:
        cfg = _parse_sigv4_secret(raw)
        return compute_aws_sigv4_headers(
            method=method,
            url=full_url,
            payload=body_bytes,
            access_key_id=cfg["access_key_id"],
            secret_access_key=cfg["secret_access_key"],
            region=cfg["region"],
            service=cfg.get("service", "bedrock"),
            session_token=cfg.get("session_token"),
        )

    if auth_type == AuthType.OAUTH2_CLIENT_CREDENTIALS:
        token = await oauth_cache.get_bearer_token(
            raw,
            allow_private=allow_private,
            allowed_hosts=allowed_hosts,
            allowed_cidrs=allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
            proxy_url=proxy_url,
            resolver=resolver,
            transport=transport,
            http_client=http_client,
        )
        return {"Authorization": f"Bearer {token}"}

    return {}
