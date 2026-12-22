"""凭据检查：录库前的格式校验，以及连通测试用的免费鉴权探针。

格式错的凭据在录入时就拒掉（400），不要等第一次调用换令牌失败、凭据被冷却了才发现。
生图、语音识别、文档解析调一次就计费，连通测试只换一次令牌验证凭据（百度 AIP、OAuth2）。
admin_service.py 已超过 500 行，这些检查单独放在这里。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from http import HTTPStatus

import httpx

from app.core.errors import AppError
from app.core.http_safety import HostResolver, IPNetwork, validate_configured_endpoint_url
from app.core.utils.json_util import loads
from app.model_hub.adapters.auth import OAuth2TokenCache
from app.model_hub.adapters.baidu_aip_auth import (
    AipTokenOptions,
    acquire_baidu_aip_token,
    parse_baidu_aip_secret,
)
from app.model_hub.domain import (
    AuthType,
    HostingType,
    ModelCredentialError,
    ModelGatewayError,
    ModelUpstreamUnavailableError,
)
from app.model_hub.domain.snapshots import CredentialSnapshot, ProviderSnapshot
from app.model_hub.routing.key_pool import credential_row_usable

__all__ = [
    "AuthProbeOptions",
    "pick_probe_credential",
    "probe_credential_auth",
    "supports_auth_probe",
    "validate_credential_secret",
]

_OAUTH2_CODE = "INVALID_OAUTH2_CREDENTIAL"
# 和 adapters/baidu_doc_parse.py 一致：令牌接口与业务接口同主机
_BAIDU_OAUTH_PATH = "/oauth/2.0/token"
_TOKEN_PROBE_AUTH = frozenset({AuthType.BAIDU_AIP, AuthType.OAUTH2_CLIENT_CREDENTIALS})


def _oauth2_error(title: str, detail: str) -> AppError:
    return AppError(
        status_code=HTTPStatus.BAD_REQUEST, code=_OAUTH2_CODE, title=title, detail=detail
    )


def _validate_oauth2(
    raw_secret: str,
    *,
    is_self_hosted: bool,
    allowed_cidrs: Sequence[IPNetwork] | None,
    require_explicit_cidr: bool,
    resolver: HostResolver | None,
) -> None:
    """OAuth2 动态凭据 JSON 必填字段齐全，且 token_url 符合出网安全约束。"""
    try:
        parsed = loads(raw_secret.strip())
    except Exception as exc:
        raise _oauth2_error(
            "OAuth2 凭据格式非法",
            "OAuth2 凭据必须是包含 token_url、client_id、client_secret 的 JSON",
        ) from exc
    if not isinstance(parsed, dict):
        raise _oauth2_error("OAuth2 凭据格式非法", "OAuth2 凭据必须是 JSON 对象")
    token_url = str(parsed.get("token_url") or "").strip()
    client_id = str(parsed.get("client_id") or "").strip()
    client_secret = str(parsed.get("client_secret") or "").strip()
    if not token_url or not client_id or not client_secret:
        raise _oauth2_error(
            "OAuth2 凭据缺少必填字段",
            "OAuth2 凭据必须包含非空的 token_url、client_id 与 client_secret",
        )
    validate_configured_endpoint_url(
        token_url,
        is_self_hosted=is_self_hosted,
        allowed_cidrs=allowed_cidrs,
        require_explicit_cidr=require_explicit_cidr,
        resolver=resolver,
    )


def _validate_baidu_aip(raw_secret: str) -> None:
    try:
        parse_baidu_aip_secret(raw_secret)
    except ModelCredentialError as exc:
        # 解析器的报错文案不含凭据内容；截断异常链，免得原始输入经 __context__ 进日志
        raise AppError(
            status_code=HTTPStatus.BAD_REQUEST,
            code="INVALID_BAIDU_AIP_CREDENTIAL",
            title="百度 AIP 凭据格式非法",
            detail=exc.detail,
        ) from None


def validate_credential_secret(
    raw_secret: str,
    *,
    auth_type: AuthType,
    is_self_hosted: bool,
    allowed_cidrs: Sequence[IPNetwork] | None,
    require_explicit_cidr: bool,
    resolver: HostResolver | None,
) -> None:
    """按鉴权方式校验凭据格式；普通 API Key 是不透明字符串，不校验。"""
    if auth_type == AuthType.OAUTH2_CLIENT_CREDENTIALS:
        _validate_oauth2(
            raw_secret,
            is_self_hosted=is_self_hosted,
            allowed_cidrs=allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
            resolver=resolver,
        )
    elif auth_type == AuthType.BAIDU_AIP:
        _validate_baidu_aip(raw_secret)


@dataclass(frozen=True, slots=True)
class AuthProbeOptions:
    """鉴权探针的出网约束，和模型调用用同一套 SSRF 规则。"""

    allowed_cidrs: Sequence[IPNetwork] | None = None
    require_explicit_cidr: bool = False
    resolver: HostResolver | None = None
    transport: httpx.AsyncBaseTransport | None = None


def supports_auth_probe(auth_type: AuthType) -> bool:
    """能不花钱验证凭据的鉴权方式：换一次令牌即可。"""
    return auth_type in _TOKEN_PROBE_AUTH


def pick_probe_credential(provider: ProviderSnapshot) -> CredentialSnapshot | None:
    """按 Key 池的顺序挑第一把可用凭据：优先级小的在前，同级权重大的在前。"""
    usable = [cred for cred in provider.credentials if credential_row_usable(cred)]
    usable.sort(key=lambda cred: (cred.priority, -cred.weight, cred.id))
    return usable[0] if usable else None


async def _probe_baidu_aip(
    provider: ProviderSnapshot, raw_secret: str, options: AuthProbeOptions
) -> str:
    oauth_url = f"{provider.base_url.rstrip('/')}{_BAIDU_OAUTH_PATH}"
    token_options = AipTokenOptions(
        oauth_url=oauth_url,
        proxy_url=provider.proxy_url,
        allow_private=provider.hosting_type == HostingType.SELF_HOSTED,
        allowed_cidrs=options.allowed_cidrs,
        require_explicit_cidr=options.require_explicit_cidr,
        resolver=options.resolver,
        transport=options.transport,
    )
    # 新建的缓存里没有令牌，一定真换一次；缓存命中说明不了凭据现在还有效
    await acquire_baidu_aip_token(OAuth2TokenCache(), raw_secret, token_options)
    return oauth_url


async def _probe_oauth2(
    provider: ProviderSnapshot, raw_secret: str, options: AuthProbeOptions
) -> str:
    try:
        # get_bearer_token 先校验凭据 JSON，格式不对抛 ModelCredentialError
        await OAuth2TokenCache().get_bearer_token(
            raw_secret,
            allow_private=provider.hosting_type == HostingType.SELF_HOSTED,
            allowed_cidrs=options.allowed_cidrs,
            require_explicit_cidr=options.require_explicit_cidr,
            proxy_url=provider.proxy_url,
            resolver=options.resolver,
            transport=options.transport,
        )
    except (ModelGatewayError, AppError):
        raise
    except Exception as exc:
        # 网络异常的请求对象带着 client_secret，from None 截断异常链
        raise ModelUpstreamUnavailableError(
            f"OAuth2 令牌接口不可达: {type(exc).__name__}"
        ) from None
    # 换令牌成功说明凭据是合法 JSON 对象
    return str(loads(raw_secret.strip()).get("token_url") or "")


async def probe_credential_auth(
    provider: ProviderSnapshot, raw_secret: str, options: AuthProbeOptions
) -> str:
    """用这把凭据换一次令牌，返回实际请求的令牌地址；凭据无效时抛 ModelCredentialError。

    只验证凭据，不调模型、不计费，也不改凭据状态（探针不该把凭据冷却掉）。
    """
    if provider.auth_type == AuthType.BAIDU_AIP:
        return await _probe_baidu_aip(provider, raw_secret, options)
    return await _probe_oauth2(provider, raw_secret, options)
