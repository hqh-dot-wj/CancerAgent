"""录库前的结构化凭据校验：OAuth2 客户端凭据、百度 AIP 的 API Key + Secret Key。

格式错的凭据在录入时就拒掉（400），不要等第一次调用换令牌失败、凭据被冷却了才发现。
admin_service.py 已超过 500 行，校验单独放在这里。
"""

from __future__ import annotations

from collections.abc import Sequence
from http import HTTPStatus

from app.core.errors import AppError
from app.core.http_safety import HostResolver, IPNetwork, validate_configured_endpoint_url
from app.core.utils.json_util import loads
from app.model_hub.adapters.baidu_aip_auth import parse_baidu_aip_secret
from app.model_hub.domain import AuthType, ModelCredentialError

__all__ = ["validate_credential_secret"]

_OAUTH2_CODE = "INVALID_OAUTH2_CREDENTIAL"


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
