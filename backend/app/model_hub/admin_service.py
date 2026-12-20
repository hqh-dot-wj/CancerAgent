"""model_hub 后台管理配置与连通性验收内部服务（由 ModelHubService 门面统一对外暴露）。"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.crypto import EnvelopeCipher
from app.core.errors import AppError
from app.core.http_safety import (
    HostResolver,
    IPNetwork,
    redact_proxy_url,
    validate_configured_endpoint_url,
    validate_proxy_url,
)
from app.core.logging import request_id_var
from app.core.utils.ids import new_prefixed_id
from app.core.utils.json_util import dumps_str, loads
from app.model_hub.catalog import ProviderPreset, get_preset, list_presets
from app.model_hub.domain import (
    AttributionContext,
    AuthType,
    CanonicalMessage,
    ChatRequest,
    CredentialStatus,
    HostingType,
    ModelCategory,
    ModelGatewayError,
    ModelHubAdminStore,
    ModerationRequest,
    RerankRequest,
    ResourceStatus,
    SovereigntyViolationError,
    SpeechSynthesizeRequest,
)
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    EmbeddingSpaceSnapshot,
    EndpointSnapshot,
    ModelPricingSpec,
    ModelSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)
from app.model_hub.gateway import ModelGateway
from app.model_hub.routing import extract_self_hosted_allowed_hosts
from app.model_hub.schemas import (
    ConnectivityTestOut,
    CredentialCreateIn,
    CredentialOut,
    EmbeddingSpaceCreateIn,
    EmbeddingSpaceOut,
    EndpointCreateIn,
    EndpointOut,
    ModelCreateIn,
    ModelOut,
    ModelRouteCreateIn,
    ModelRouteOut,
    ModelTemplateOut,
    PricingConfigIn,
    ProviderCreateIn,
    ProviderOut,
    ProviderPresetOut,
)

logger = logging.getLogger("app.model_hub.admin")


def mask_secret_prefix(raw_key: str) -> str:
    """生成用于后台展示的安全脱敏前缀（绝不泄露完整明文密钥）。"""
    cleaned = raw_key.strip()
    if len(cleaned) <= 3:
        return "***"
    if len(cleaned) <= 8:
        return f"{cleaned[:2]}***"
    return f"{cleaned[:5]}...{cleaned[-3:]}"


def _validate_oauth2_credential_payload(
    raw_secret: str,
    *,
    is_self_hosted: bool,
    allowed_cidrs: Sequence[IPNetwork] | None,
    require_explicit_cidr: bool,
    resolver: HostResolver | None,
) -> None:
    """录库前校验 OAuth2 动态凭据 JSON 与 token_url 出网安全性。"""
    try:
        parsed = loads(raw_secret.strip())
    except Exception as exc:
        raise AppError(
            status_code=400,
            code="INVALID_OAUTH2_CREDENTIAL",
            title="OAuth2 凭据格式非法",
            detail="OAuth2 凭据必须是包含 token_url、client_id、client_secret 的 JSON",
        ) from exc
    if not isinstance(parsed, dict):
        raise AppError(
            status_code=400,
            code="INVALID_OAUTH2_CREDENTIAL",
            title="OAuth2 凭据格式非法",
            detail="OAuth2 凭据必须是 JSON 对象",
        )
    token_url = str(parsed.get("token_url") or "").strip()
    client_id = str(parsed.get("client_id") or "").strip()
    client_secret = str(parsed.get("client_secret") or "").strip()
    if not token_url or not client_id or not client_secret:
        raise AppError(
            status_code=400,
            code="INVALID_OAUTH2_CREDENTIAL",
            title="OAuth2 凭据缺少必填字段",
            detail="OAuth2 凭据必须包含非空的 token_url、client_id 与 client_secret",
        )
    validate_configured_endpoint_url(
        token_url,
        is_self_hosted=is_self_hosted,
        allowed_cidrs=allowed_cidrs,
        require_explicit_cidr=require_explicit_cidr,
        resolver=resolver,
    )


def _preset_to_out(preset: ProviderPreset) -> ProviderPresetOut:
    return ProviderPresetOut(
        key=preset.key,
        display_name=preset.display_name,
        hosting_type=preset.hosting_type,
        data_residency=preset.data_residency,
        chat_protocol=preset.chat_protocol,
        embed_protocol=preset.embed_protocol,
        rerank_protocol=preset.rerank_protocol,
        dialect=preset.dialect,
        auth_type=preset.auth_type,
        default_base_url=preset.default_base_url,
        default_rerank_url=preset.default_rerank_url,
        embed_batch_limit=preset.embed_batch_limit,
        recommended_models=[
            ModelTemplateOut(
                model_name=m.model_name,
                display_name=m.display_name,
                category=m.category,
                tier=m.tier,
                max_context_tokens=m.max_context_tokens,
                capabilities=list(m.capabilities),
                default_dims=m.default_dims,
                protocol_override=m.protocol_override,
            )
            for m in preset.recommended_models
        ],
    )


def _credential_to_out(snap: CredentialSnapshot) -> CredentialOut:
    return CredentialOut(
        id=snap.id,
        provider_id=snap.provider_id,
        label=snap.label,
        secret_prefix=snap.secret_prefix,
        weight=snap.weight,
        priority=snap.priority,
        status=snap.status,
        cooldown_until=snap.cooldown_until,
    )


def _endpoint_to_out(snap: EndpointSnapshot) -> EndpointOut:
    return EndpointOut(
        id=snap.id,
        provider_id=snap.provider_id,
        name=snap.name,
        base_url=snap.base_url,
        max_concurrency=snap.max_concurrency,
        weight=snap.weight,
        status=snap.status,
    )


def _provider_to_out(snap: ProviderSnapshot) -> ProviderOut:
    return ProviderOut(
        id=snap.id,
        preset_key=snap.preset_key,
        name=snap.name,
        hosting_type=snap.hosting_type,
        data_residency=snap.data_residency,
        chat_protocol=snap.chat_protocol,
        embed_protocol=snap.embed_protocol,
        rerank_protocol=snap.rerank_protocol,
        dialect=snap.dialect,
        auth_type=snap.auth_type,
        base_url=snap.base_url,
        rerank_url=snap.rerank_url,
        proxy_url=redact_proxy_url(snap.proxy_url),
        rate_limits=dict(snap.rate_limits),
        embed_batch_limit=snap.embed_batch_limit,
        status=snap.status,
        credentials=[_credential_to_out(c) for c in snap.credentials],
        endpoints=[_endpoint_to_out(e) for e in snap.endpoints],
    )


def _model_to_out(snap: ModelSnapshot) -> ModelOut:
    return ModelOut(
        id=snap.id,
        provider_id=snap.provider_id,
        category=snap.category,
        model_name=snap.model_name,
        display_name=snap.display_name,
        tier=snap.tier,
        capabilities=sorted(snap.capabilities, key=lambda c: c.value),
        max_context_tokens=snap.max_context_tokens,
        max_output_tokens=snap.max_output_tokens,
        ttft_timeout_seconds=snap.ttft_timeout_seconds,
        total_timeout_seconds=snap.total_timeout_seconds,
        default_params=dict(snap.default_params),
        pricing=PricingConfigIn(
            input_per_1m_cny=snap.pricing.input_per_1m_cny,
            output_per_1m_cny=snap.pricing.output_per_1m_cny,
            reasoning_per_1m_cny=snap.pricing.reasoning_per_1m_cny,
            cached_input_per_1m_cny=snap.pricing.cached_input_per_1m_cny,
            unit_price_cny=snap.pricing.unit_price_cny,
            unit_scale=snap.pricing.unit_scale,
        ),
        rate_limits=dict(snap.rate_limits),
        long_context_upgrade_model_id=snap.long_context_upgrade_model_id,
        vision_upgrade_model_id=snap.vision_upgrade_model_id,
        protocol_override=snap.protocol_override,
        api_options=dict(snap.api_options),
        status=snap.status,
    )


def _space_to_out(snap: EmbeddingSpaceSnapshot) -> EmbeddingSpaceOut:
    return EmbeddingSpaceOut(
        id=snap.id,
        name=snap.name,
        model_id=snap.model_id,
        model_version=snap.model_version,
        dims=snap.dims,
        input_format=snap.input_format,
        vector_type=snap.vector_type,
    )


def _route_to_out(snap: RouteGroupSnapshot) -> ModelRouteOut:
    return ModelRouteOut(
        id=snap.id,
        alias=snap.alias,
        category=snap.category,
        primary_model_id=snap.primary_model_id,
        economy_model_id=snap.economy_model_id,
        fallback_model_ids=list(snap.fallback_model_ids),
        max_data_residency=snap.max_data_residency,
        status=snap.status,
    )


class ModelHubAdminService:
    """model_hub 后台管理配置 CRUD、审计追踪与连通性探针子服务。"""

    def __init__(
        self,
        *,
        store: ModelHubAdminStore,
        gateway: ModelGateway,
        cipher: EnvelopeCipher,
        audit_session: AsyncSession | None = None,
        allowed_cidrs: Sequence[IPNetwork] | None = None,
        require_explicit_cidr: bool = False,
        host_resolver: HostResolver | None = None,
    ) -> None:
        self._store = store
        self._gateway = gateway
        self._cipher = cipher
        self._audit_session = audit_session
        self._allowed_cidrs: tuple[IPNetwork, ...] | None = (
            tuple(allowed_cidrs) if allowed_cidrs is not None else None
        )
        self._require_explicit_cidr = require_explicit_cidr
        self._host_resolver = host_resolver

    async def _audit(
        self,
        *,
        actor_id: str,
        action: str,
        resource_type: str,
        resource_id: str,
        summary: dict[str, Any],
        client_ip: str | None = None,
    ) -> None:
        if self._audit_session is None:
            return
        await record_audit(
            self._audit_session,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            summary=summary,
            ip=client_ip,
            request_id=request_id_var.get() or None,
        )

    def list_provider_presets(self) -> list[ProviderPresetOut]:
        return [_preset_to_out(p) for p in list_presets()]

    async def create_provider(
        self,
        payload: ProviderCreateIn,
        *,
        actor_id: str = "system",
        client_ip: str | None = None,
    ) -> ProviderOut:
        preset = get_preset(payload.preset_key)
        if preset is None:
            raise AppError(
                status_code=400,
                code="UNKNOWN_PROVIDER_PRESET",
                title="未知的供应商预设标识",
                detail=f"不支持的 preset_key: {payload.preset_key}",
            )

        if payload.hosting_type == HostingType.SELF_HOSTED and (
            preset.hosting_type != HostingType.SELF_HOSTED
        ):
            raise AppError(
                status_code=400,
                code="INVALID_HOSTING_TYPE_OVERRIDE",
                title="不允许覆盖预设部署归属类型",
                detail=f"预设 {preset.key} 属于公有云预设，禁止覆写为 self_hosted",
            )

        hosting_type = payload.hosting_type or preset.hosting_type
        is_self = hosting_type == HostingType.SELF_HOSTED
        base_url = validate_configured_endpoint_url(
            payload.base_url or preset.default_base_url,
            is_self_hosted=is_self,
            allowed_cidrs=self._allowed_cidrs,
            require_explicit_cidr=self._require_explicit_cidr,
            resolver=self._host_resolver,
        )
        raw_rerank_url = payload.rerank_url or preset.default_rerank_url
        rerank_url = (
            validate_configured_endpoint_url(
                raw_rerank_url,
                is_self_hosted=is_self,
                allowed_cidrs=self._allowed_cidrs,
                require_explicit_cidr=self._require_explicit_cidr,
                resolver=self._host_resolver,
            )
            if raw_rerank_url
            else None
        )
        validated_proxy_url = (
            validate_proxy_url(
                payload.proxy_url,
                allowed_cidrs=self._allowed_cidrs,
                require_explicit_cidr=self._require_explicit_cidr,
                resolver=self._host_resolver,
            )
            if payload.proxy_url and payload.proxy_url.strip()
            else None
        )
        eff_auth_type = payload.auth_type or preset.auth_type

        provider_id = new_prefixed_id("prv")
        headers_enc: str | None = None
        if payload.custom_headers:
            headers_enc = self._cipher.encrypt(
                dumps_str(payload.custom_headers),
                aad=f"provider_headers:{provider_id}",
            )

        initial_creds: tuple[CredentialSnapshot, ...] = ()
        if payload.initial_api_key is not None:
            raw_key = payload.initial_api_key.get_secret_value().strip()
            if raw_key:
                if eff_auth_type == AuthType.OAUTH2_CLIENT_CREDENTIALS:
                    _validate_oauth2_credential_payload(
                        raw_key,
                        is_self_hosted=is_self,
                        allowed_cidrs=self._allowed_cidrs,
                        require_explicit_cidr=self._require_explicit_cidr,
                        resolver=self._host_resolver,
                    )
                cred_id = new_prefixed_id("cred")
                secret_enc = self._cipher.encrypt(
                    raw_key,
                    aad=f"provider_credential:{cred_id}",
                )
                initial_creds = (
                    CredentialSnapshot(
                        id=cred_id,
                        provider_id=provider_id,
                        label="primary",
                        secret_enc=secret_enc,
                        secret_prefix=mask_secret_prefix(raw_key),
                        weight=100,
                        priority=0,
                        status=CredentialStatus.ENABLED,
                    ),
                )

        snapshot = ProviderSnapshot(
            id=provider_id,
            preset_key=preset.key,
            name=payload.name.strip(),
            hosting_type=hosting_type,
            data_residency=payload.data_residency or preset.data_residency,
            chat_protocol=payload.chat_protocol or preset.chat_protocol,
            embed_protocol=(
                payload.embed_protocol
                if payload.embed_protocol is not None
                else preset.embed_protocol
            ),
            rerank_protocol=(
                payload.rerank_protocol
                if payload.rerank_protocol is not None
                else preset.rerank_protocol
            ),
            dialect=payload.dialect or preset.dialect,
            auth_type=eff_auth_type,
            base_url=base_url,
            rerank_url=rerank_url,
            proxy_url=validated_proxy_url,
            custom_headers_enc=headers_enc,
            rate_limits=dict(payload.rate_limits),
            embed_batch_limit=payload.embed_batch_limit or preset.embed_batch_limit,
            status=ResourceStatus.ENABLED,
            credentials=initial_creds,
        )
        extract_self_hosted_allowed_hosts(
            snapshot,
            allowed_cidrs=self._allowed_cidrs,
            require_explicit_cidr=self._require_explicit_cidr,
            resolver=self._host_resolver,
        )

        saved = await self._store.create_provider(snapshot)
        await self._audit(
            actor_id=actor_id,
            action="model_hub.provider.create",
            resource_type="provider",
            resource_id=saved.id,
            summary={
                "name": saved.name,
                "preset_key": saved.preset_key,
                "hosting_type": saved.hosting_type.value,
                "data_residency": saved.data_residency.value,
                "has_initial_key": bool(initial_creds),
            },
            client_ip=client_ip,
        )
        return _provider_to_out(saved)

    async def list_providers(self) -> list[ProviderOut]:
        rows = await self._store.list_providers()
        return [_provider_to_out(r) for r in rows]

    async def add_credential(
        self,
        provider_id: str,
        payload: CredentialCreateIn,
        *,
        actor_id: str = "system",
        client_ip: str | None = None,
    ) -> CredentialOut:
        provider = await self._store.get_provider(provider_id)
        if provider is None:
            raise AppError(
                status_code=404,
                code="PROVIDER_NOT_FOUND",
                title="模型供应商不存在",
                detail=f"找不到供应商 provider_id={provider_id}",
            )

        raw_key = payload.api_key.get_secret_value().strip()
        if provider.auth_type == AuthType.OAUTH2_CLIENT_CREDENTIALS:
            _validate_oauth2_credential_payload(
                raw_key,
                is_self_hosted=provider.hosting_type == HostingType.SELF_HOSTED,
                allowed_cidrs=self._allowed_cidrs,
                require_explicit_cidr=self._require_explicit_cidr,
                resolver=self._host_resolver,
            )
        cred_id = new_prefixed_id("cred")
        secret_enc = self._cipher.encrypt(raw_key, aad=f"provider_credential:{cred_id}")
        cred = CredentialSnapshot(
            id=cred_id,
            provider_id=provider_id,
            label=payload.label.strip(),
            secret_enc=secret_enc,
            secret_prefix=mask_secret_prefix(raw_key),
            weight=payload.weight,
            priority=payload.priority,
            status=CredentialStatus.ENABLED,
        )
        saved = await self._store.add_credential(cred)
        await self._audit(
            actor_id=actor_id,
            action="model_hub.credential.add",
            resource_type="provider_credential",
            resource_id=saved.id,
            summary={
                "provider_id": provider_id,
                "label": saved.label,
                "secret_prefix": saved.secret_prefix,
                "priority": saved.priority,
            },
            client_ip=client_ip,
        )
        return _credential_to_out(saved)

    async def add_endpoint(
        self,
        provider_id: str,
        payload: EndpointCreateIn,
        *,
        actor_id: str = "system",
        client_ip: str | None = None,
    ) -> EndpointOut:
        provider = await self._store.get_provider(provider_id)
        if provider is None:
            raise AppError(
                status_code=404,
                code="PROVIDER_NOT_FOUND",
                title="模型供应商不存在",
                detail=f"找不到供应商 provider_id={provider_id}",
            )

        is_self = provider.hosting_type == HostingType.SELF_HOSTED
        validated_url = validate_configured_endpoint_url(
            payload.base_url,
            is_self_hosted=is_self,
            allowed_cidrs=self._allowed_cidrs,
            require_explicit_cidr=self._require_explicit_cidr,
            resolver=self._host_resolver,
        )
        ep = EndpointSnapshot(
            id=new_prefixed_id("ep"),
            provider_id=provider_id,
            name=payload.name.strip(),
            base_url=validated_url,
            max_concurrency=payload.max_concurrency,
            weight=payload.weight,
            status=ResourceStatus.ENABLED,
        )
        saved = await self._store.add_endpoint(ep)
        await self._audit(
            actor_id=actor_id,
            action="model_hub.endpoint.add",
            resource_type="provider_endpoint",
            resource_id=saved.id,
            summary={
                "provider_id": provider_id,
                "name": saved.name,
                "base_url": saved.base_url,
                "max_concurrency": saved.max_concurrency,
            },
            client_ip=client_ip,
        )
        return _endpoint_to_out(saved)

    async def create_model(
        self,
        payload: ModelCreateIn,
        *,
        actor_id: str = "system",
        client_ip: str | None = None,
    ) -> ModelOut:
        provider = await self._store.get_provider(payload.provider_id)
        if provider is None:
            raise AppError(
                status_code=404,
                code="PROVIDER_NOT_FOUND",
                title="关联的模型供应商不存在",
                detail=f"找不到供应商 provider_id={payload.provider_id}",
            )

        model = ModelSnapshot(
            id=new_prefixed_id("mdl"),
            provider_id=payload.provider_id,
            category=payload.category,
            model_name=payload.model_name.strip(),
            display_name=payload.display_name.strip(),
            tier=payload.tier,
            capabilities=frozenset(payload.capabilities),
            max_context_tokens=payload.max_context_tokens,
            max_output_tokens=payload.max_output_tokens,
            ttft_timeout_seconds=payload.ttft_timeout_seconds,
            total_timeout_seconds=payload.total_timeout_seconds,
            default_params=dict(payload.default_params),
            pricing=ModelPricingSpec(
                input_per_1m_cny=payload.pricing.input_per_1m_cny,
                output_per_1m_cny=payload.pricing.output_per_1m_cny,
                reasoning_per_1m_cny=payload.pricing.reasoning_per_1m_cny,
                cached_input_per_1m_cny=payload.pricing.cached_input_per_1m_cny,
                unit_price_cny=payload.pricing.unit_price_cny,
                unit_scale=payload.pricing.unit_scale,
            ),
            rate_limits=dict(payload.rate_limits),
            long_context_upgrade_model_id=payload.long_context_upgrade_model_id,
            vision_upgrade_model_id=payload.vision_upgrade_model_id,
            protocol_override=payload.protocol_override,
            api_options=dict(payload.api_options),
            status=ResourceStatus.ENABLED,
        )
        saved = await self._store.create_model(model)
        await self._audit(
            actor_id=actor_id,
            action="model_hub.model.create",
            resource_type="model",
            resource_id=saved.id,
            summary={
                "provider_id": saved.provider_id,
                "category": saved.category.value,
                "model_name": saved.model_name,
                "tier": saved.tier.value,
            },
            client_ip=client_ip,
        )
        return _model_to_out(saved)

    async def list_models(self, *, category: ModelCategory | None = None) -> list[ModelOut]:
        rows = await self._store.list_models(category=category.value if category else None)
        return [_model_to_out(r) for r in rows]

    async def create_embedding_space(
        self,
        payload: EmbeddingSpaceCreateIn,
        *,
        actor_id: str = "system",
        client_ip: str | None = None,
    ) -> EmbeddingSpaceOut:
        model = await self._store.get_model(payload.model_id)
        if model is None:
            raise AppError(
                status_code=404,
                code="MODEL_NOT_FOUND",
                title="关联的向量模型不存在",
                detail=f"找不到模型 model_id={payload.model_id}",
            )
        if model.category != ModelCategory.EMBEDDING:
            raise AppError(
                status_code=400,
                code="INVALID_EMBEDDING_MODEL_CATEGORY",
                title="向量空间只能绑定向量模型",
                detail=(
                    f"模型 {model.display_name} 的类别为 {model.category.value}，不能创建向量空间"
                ),
            )

        saved = await self._store.create_embedding_space(
            name=payload.name.strip(),
            model_id=payload.model_id,
            model_version=payload.model_version.strip(),
            dims=payload.dims,
            input_format=payload.input_format,
            vector_type=payload.vector_type,
        )
        await self._audit(
            actor_id=actor_id,
            action="model_hub.embedding_space.create",
            resource_type="embedding_space",
            resource_id=str(saved.id),
            summary={
                "name": saved.name,
                "model_id": saved.model_id,
                "dims": saved.dims,
            },
            client_ip=client_ip,
        )
        return _space_to_out(saved)

    async def list_embedding_spaces(self) -> list[EmbeddingSpaceOut]:
        rows = await self._store.list_embedding_spaces()
        return [_space_to_out(r) for r in rows]

    async def create_route(
        self,
        payload: ModelRouteCreateIn,
        *,
        actor_id: str = "system",
        client_ip: str | None = None,
    ) -> ModelRouteOut:
        existing = await self._store.get_route_by_alias(payload.alias)
        if existing is not None:
            raise AppError(
                status_code=409,
                code="MODEL_ROUTE_ALIAS_CONFLICT",
                title="模型路由别名已存在",
                detail=f"路由别名 {payload.alias} 已被占用",
            )

        all_referenced = [payload.primary_model_id]
        if payload.economy_model_id:
            all_referenced.append(payload.economy_model_id)
        all_referenced.extend(payload.fallback_model_ids)

        for ref_id in all_referenced:
            m = await self._store.get_model(ref_id)
            if m is None:
                raise AppError(
                    status_code=404,
                    code="ROUTE_TARGET_MODEL_NOT_FOUND",
                    title="路由引用的目标模型不存在",
                    detail=f"找不到模型 model_id={ref_id}",
                )
            if m.category != payload.category:
                raise AppError(
                    status_code=400,
                    code="ROUTE_CATEGORY_MISMATCH",
                    title="路由组与目标模型类别不一致",
                    detail=(
                        f"模型 {m.display_name} 类别为 {m.category.value}，"
                        f"与路由类别 {payload.category.value} 不匹配"
                    ),
                )
            prov = await self._store.get_provider(m.provider_id)
            if prov is not None and not payload.max_data_residency.allows_target(
                prov.data_residency
            ):
                raise SovereigntyViolationError(
                    f"模型 {m.display_name} 所在供应商驻留域为 {prov.data_residency.value}，"
                    f"超出路由组设定的最高驻留边界 {payload.max_data_residency.value}"
                )

        route = RouteGroupSnapshot(
            id=new_prefixed_id("mrt"),
            alias=payload.alias,
            category=payload.category,
            primary_model_id=payload.primary_model_id,
            economy_model_id=payload.economy_model_id,
            fallback_model_ids=tuple(payload.fallback_model_ids),
            max_data_residency=payload.max_data_residency,
            status=ResourceStatus.ENABLED,
        )
        saved = await self._store.create_route(route, description=payload.description)
        await self._audit(
            actor_id=actor_id,
            action="model_hub.route.create",
            resource_type="model_route",
            resource_id=saved.id,
            summary={
                "alias": saved.alias,
                "category": saved.category.value,
                "primary_model_id": saved.primary_model_id,
                "fallback_count": len(saved.fallback_model_ids),
                "max_data_residency": saved.max_data_residency.value,
            },
            client_ip=client_ip,
        )
        return _route_to_out(saved)

    async def list_routes(self) -> list[ModelRouteOut]:
        rows = await self._store.list_routes()
        return [_route_to_out(r) for r in rows]

    async def test_model_connectivity(self, model_id: str) -> ConnectivityTestOut:
        """对指定模型发起真实最小开销探针请求（M0 核心验收能力：后台添加模型并测试连通）。"""
        model = await self._store.get_model(model_id)
        if model is None:
            raise AppError(
                status_code=404,
                code="MODEL_NOT_FOUND",
                title="待测试的模型不存在",
                detail=f"找不到模型 model_id={model_id}",
            )

        provider = await self._store.get_provider(model.provider_id)
        if provider is None:
            raise AppError(
                status_code=404,
                code="PROVIDER_NOT_FOUND",
                title="模型关联的供应商不存在",
                detail=f"找不到供应商 provider_id={model.provider_id}",
            )

        probe_attr = AttributionContext(max_data_residency=provider.data_residency)
        started = time.perf_counter()
        try:
            if model.category == ModelCategory.LLM:
                chat_resp = await self._gateway.chat(
                    ChatRequest(
                        model_or_route=model.id,
                        messages=(CanonicalMessage.user("ping"),),
                        max_output_tokens=16,
                        temperature=0.0,
                        attribution=probe_attr,
                    )
                )
                preview = chat_resp.text.strip()[:80] or "<ok>"
                return ConnectivityTestOut(
                    ok=True,
                    model_id=model.id,
                    category=model.category,
                    latency_ms=chat_resp.latency_ms,
                    detail=f"对话探针响应正常: {preview}",
                    credential_id=chat_resp.route_trace.credential_id,
                    endpoint_url=chat_resp.route_trace.endpoint_url,
                )

            if model.category == ModelCategory.MODERATION:
                mod_resp = await self._gateway.moderate(
                    ModerationRequest(model_or_route=model.id, text="ping", attribution=probe_attr)
                )
                return ConnectivityTestOut(
                    ok=True,
                    model_id=model.id,
                    category=model.category,
                    latency_ms=mod_resp.latency_ms,
                    detail=f"安全审核探针响应正常 (flagged={mod_resp.flagged})",
                    credential_id=mod_resp.route_trace.credential_id,
                    endpoint_url=mod_resp.route_trace.endpoint_url,
                )

            if model.category == ModelCategory.SPEECH_TTS:
                tts_resp = await self._gateway.synthesize(
                    SpeechSynthesizeRequest(
                        model_or_route=model.id,
                        text="ping",
                        attribution=probe_attr,
                    )
                )
                return ConnectivityTestOut(
                    ok=True,
                    model_id=model.id,
                    category=model.category,
                    latency_ms=tts_resp.latency_ms,
                    detail=f"语音合成探针响应正常 ({len(tts_resp.audio_bytes)}B)",
                    credential_id=tts_resp.route_trace.credential_id,
                    endpoint_url=tts_resp.route_trace.endpoint_url,
                )

            if model.category == ModelCategory.EMBEDDING:
                default_dims = int(model.default_params.get("dims", 1024) or 1024)
                dims, lat, cred_id, ep_url = await self._gateway.probe_embedding_model(
                    model.id,
                    dims=default_dims,
                )
                return ConnectivityTestOut(
                    ok=True,
                    model_id=model.id,
                    category=model.category,
                    latency_ms=lat,
                    detail=f"向量化探针响应正常，实际返回向量维度: {dims}",
                    credential_id=cred_id,
                    endpoint_url=ep_url,
                )

            if model.category == ModelCategory.RERANK:
                rerank_resp = await self._gateway.rerank(
                    RerankRequest(
                        model_or_route=model.id,
                        query="ping",
                        documents=("ping",),
                        top_n=1,
                        attribution=probe_attr,
                    )
                )
                return ConnectivityTestOut(
                    ok=True,
                    model_id=model.id,
                    category=model.category,
                    latency_ms=rerank_resp.latency_ms,
                    detail=f"重排探针响应正常，返回条目数: {len(rerank_resp.items)}",
                    credential_id=rerank_resp.route_trace.credential_id,
                    endpoint_url=rerank_resp.route_trace.endpoint_url,
                )

            lat = round((time.perf_counter() - started) * 1000.0, 2)
            return ConnectivityTestOut(
                ok=True,
                model_id=model.id,
                category=model.category,
                latency_ms=lat,
                detail=f"扩展模型类别 {model.category.value} 配置语法校验通过",
                endpoint_url=provider.base_url,
            )
        except ModelGatewayError as exc:
            lat = round((time.perf_counter() - started) * 1000.0, 2)
            logger.warning(
                "Connectivity test failed model_id=%s code=%s upstream_detail=%r",
                model.id,
                exc.code,
                exc.upstream_detail,
            )
            return ConnectivityTestOut(
                ok=False,
                model_id=model.id,
                category=model.category,
                latency_ms=lat,
                detail=f"[{exc.code}] {exc.detail or exc.title}",
            )
