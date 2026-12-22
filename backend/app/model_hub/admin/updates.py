"""PATCH 请求转成要改的列，并做和新建同口径的校验（docs/design/model-hub-v2.md 第 6.2–6.6 节）。

字段不传 = 不改；可空列显式传 null = 清空；非空列显式传 null 当作不改。
返回的 changes 是「列名 → 新值」：枚举存取值，嵌套对象存字典，交给 ModelHubManageStore 落库。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from app.core.crypto import EnvelopeCipher
from app.core.http_safety import (
    HostResolver,
    IPNetwork,
    validate_configured_endpoint_url,
    validate_proxy_url,
)
from app.core.utils.json_util import dumps_str
from app.model_hub.admin.errors import bad_request, not_found
from app.model_hub.domain import (
    AuthType,
    DataResidency,
    HostingType,
    ModelCapability,
    ModelCategory,
    ResourceStatus,
    SovereigntyViolationError,
)
from app.model_hub.domain.snapshots import (
    ModelSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)
from app.model_hub.schemas.manage import (
    CredentialUpdateIn,
    EndpointUpdateIn,
    ModelUpdateIn,
    ProviderUpdateIn,
    RouteUpdateIn,
)

__all__ = [
    "ROUTE_TARGET_FIELDS",
    "UPGRADE_FIELDS",
    "RouteTargets",
    "UrlPolicy",
    "check_route_targets",
    "credential_changes",
    "dims_of",
    "endpoint_changes",
    "model_changes",
    "provider_changes",
    "route_changes",
    "upgrade_issue",
]

_NONE: frozenset[str] = frozenset()
_PROVIDER_NULLABLE = frozenset({"embed_protocol", "rerank_protocol"})
# 地址与请求头要另外校验或加密，不走通用映射
_PROVIDER_SPECIAL = frozenset({"base_url", "rerank_url", "proxy_url", "custom_headers"})
UPGRADE_FIELDS = ("long_context_upgrade_model_id", "vision_upgrade_model_id")
_MODEL_NULLABLE = frozenset({*UPGRADE_FIELDS, "protocol_override"})
_ROUTE_NULLABLE = frozenset({"economy_model_id", "description"})
# 改了这些才要重新校验路由的目标模型
ROUTE_TARGET_FIELDS = frozenset(
    {"primary_model_id", "economy_model_id", "fallback_model_ids", "max_data_residency"}
)


@dataclass(frozen=True, slots=True)
class UrlPolicy:
    """改地址时的出网校验，和新建供应商、节点同一套规则。"""

    allowed_cidrs: Sequence[IPNetwork] | None = None
    require_explicit_cidr: bool = False
    resolver: HostResolver | None = None

    def endpoint(self, url: str, *, is_self_hosted: bool) -> str:
        return validate_configured_endpoint_url(
            url,
            is_self_hosted=is_self_hosted,
            allowed_cidrs=self.allowed_cidrs,
            require_explicit_cidr=self.require_explicit_cidr,
            resolver=self.resolver,
        )

    def proxy(self, url: str) -> str:
        return validate_proxy_url(
            url,
            allowed_cidrs=self.allowed_cidrs,
            require_explicit_cidr=self.require_explicit_cidr,
            resolver=self.resolver,
        )


def _column_value(value: object) -> object:
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, BaseModel):
        return value.model_dump()
    return value


def _given(payload: BaseModel) -> dict[str, Any]:
    """显式传了的字段，含显式的 null。"""
    return {name: getattr(payload, name) for name in payload.model_fields_set}


def _plain_changes(
    given: Mapping[str, Any], *, nullable: frozenset[str], skip: frozenset[str] = _NONE
) -> dict[str, Any]:
    return {
        name: _column_value(value)
        for name, value in given.items()
        if name not in skip and (value is not None or name in nullable)
    }


def _headers_enc(
    provider: ProviderSnapshot, headers: dict[str, str] | None, cipher: EnvelopeCipher
) -> str | None:
    """和新建一致：自定义请求头鉴权至少要有一个名称和值都不为空的请求头。"""
    usable = any(name.strip() and value.strip() for name, value in (headers or {}).items())
    if provider.auth_type == AuthType.CUSTOM_HEADERS and not usable:
        raise bad_request(
            "MODEL_CUSTOM_HEADERS_REQUIRED",
            "自定义请求头鉴权缺少请求头",
            "custom_headers 至少要有一个名称和值都不为空的请求头",
        )
    if not headers:
        return None
    return cipher.encrypt(dumps_str(headers), aad=f"provider_headers:{provider.id}")


def provider_changes(
    provider: ProviderSnapshot,
    payload: ProviderUpdateIn,
    policy: UrlPolicy,
    cipher: EnvelopeCipher,
) -> dict[str, Any]:
    given = _given(payload)
    changes = _plain_changes(given, nullable=_PROVIDER_NULLABLE, skip=_PROVIDER_SPECIAL)
    is_self = provider.hosting_type == HostingType.SELF_HOSTED
    if given.get("base_url"):
        changes["base_url"] = policy.endpoint(given["base_url"], is_self_hosted=is_self)
    if "rerank_url" in given:
        rerank_url = given["rerank_url"]
        changes["rerank_url"] = (
            policy.endpoint(rerank_url, is_self_hosted=is_self) if rerank_url else None
        )
    if "proxy_url" in given:
        proxy_url = (given["proxy_url"] or "").strip()
        changes["proxy_url"] = policy.proxy(proxy_url) if proxy_url else None
    if "custom_headers" in given:
        changes["custom_headers_enc"] = _headers_enc(provider, given["custom_headers"], cipher)
    return changes


def credential_changes(payload: CredentialUpdateIn) -> dict[str, Any]:
    return _plain_changes(_given(payload), nullable=_NONE)


def endpoint_changes(
    provider: ProviderSnapshot, payload: EndpointUpdateIn, policy: UrlPolicy
) -> dict[str, Any]:
    given = _given(payload)
    changes = _plain_changes(given, nullable=_NONE, skip=frozenset({"base_url"}))
    if given.get("base_url"):
        is_self = provider.hosting_type == HostingType.SELF_HOSTED
        changes["base_url"] = policy.endpoint(given["base_url"], is_self_hosted=is_self)
    return changes


def model_changes(payload: ModelUpdateIn) -> dict[str, Any]:
    given = _given(payload)
    changes = _plain_changes(given, nullable=_MODEL_NULLABLE, skip=frozenset({"capabilities"}))
    for name in UPGRADE_FIELDS:
        if name in changes:
            changes[name] = changes[name] or None
    if given.get("capabilities") is not None:
        changes["capabilities"] = sorted({cap.value for cap in given["capabilities"]})
    return changes


def upgrade_issue(target: ModelSnapshot | None, *, need_vision: bool, model_id: str) -> str | None:
    """升级目标存在、是对话模型、不是自己；视觉升级目标还要有视觉能力。"""
    if target is None:
        return "不存在"
    if target.id == model_id:
        return "不能是模型自己"
    if target.category != ModelCategory.LLM:
        return f"类别为 {target.category.value}，不是对话模型"
    if need_vision and ModelCapability.VISION not in target.capabilities:
        return "没有视觉能力"
    return None


def dims_of(params: Mapping[str, Any]) -> int | None:
    """default_params 里的向量维度；没配或不是正整数时为 None（和连通探针同一口径）。"""
    raw = params.get("dims")
    if isinstance(raw, str) and raw.strip().isdigit():
        raw = int(raw)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return None
    return raw


def route_changes(payload: RouteUpdateIn) -> dict[str, Any]:
    changes = _plain_changes(_given(payload), nullable=_ROUTE_NULLABLE)
    if "economy_model_id" in changes:
        changes["economy_model_id"] = changes["economy_model_id"] or None
    if "fallback_model_ids" in changes:
        changes["fallback_model_ids"] = list(dict.fromkeys(changes["fallback_model_ids"]))
    return changes


@dataclass(frozen=True, slots=True)
class RouteTargets:
    """改完以后路由会用到的模型与驻留上限。"""

    category: ModelCategory
    primary: str
    economy: str | None
    fallbacks: tuple[str, ...]
    residency: DataResidency

    @classmethod
    def after(cls, route: RouteGroupSnapshot, changes: Mapping[str, Any]) -> RouteTargets:
        return cls(
            category=route.category,
            primary=changes.get("primary_model_id", route.primary_model_id),
            economy=changes.get("economy_model_id", route.economy_model_id),
            fallbacks=tuple(changes.get("fallback_model_ids", route.fallback_model_ids)),
            residency=DataResidency(changes.get("max_data_residency", route.max_data_residency)),
        )

    def model_ids(self) -> list[str]:
        economy = [self.economy] if self.economy else []
        return list(dict.fromkeys([self.primary, *economy, *self.fallbacks]))


def check_route_targets(
    targets: RouteTargets,
    models: Mapping[str, ModelSnapshot],
    providers: Mapping[str, ProviderSnapshot],
) -> None:
    """和新建同口径：模型存在、类别一致、驻留不越界；另外主模型不能是已停用的。"""
    for model_id in targets.model_ids():
        model = models.get(model_id)
        if model is None:
            raise not_found(
                "ROUTE_TARGET_MODEL_NOT_FOUND", "路由引用的目标模型不存在", f"找不到模型 {model_id}"
            )
        if model.category != targets.category:
            raise bad_request(
                "ROUTE_CATEGORY_MISMATCH",
                "路由组与目标模型类别不一致",
                f"模型 {model.display_name} 类别为 {model.category.value}，"
                f"与路由类别 {targets.category.value} 不匹配",
            )
        provider = providers.get(model.provider_id)
        if provider is not None and not targets.residency.allows_target(provider.data_residency):
            raise SovereigntyViolationError(
                f"模型 {model.display_name} 所在供应商驻留域为 {provider.data_residency.value}，"
                f"超出路由组设定的最高驻留边界 {targets.residency.value}"
            )
    primary = models[targets.primary]
    if primary.status != ResourceStatus.ENABLED:
        raise bad_request(
            "ROUTE_TARGET_MODEL_DISABLED",
            "路由的主模型已停用",
            f"主模型 {primary.display_name} 已停用，请先启用或换一个主模型",
        )
