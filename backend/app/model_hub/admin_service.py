"""model_hub 后台管理配置与连通性验收内部服务（由 ModelHubService 门面统一对外暴露）。"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from http import HTTPStatus
from typing import Any

import httpx
from sqlalchemy.exc import IntegrityError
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
from app.model_hub.credential_checks import (
    AuthProbeOptions,
    pick_probe_credential,
    probe_credential_auth,
    supports_auth_probe,
    validate_credential_secret,
)
from app.model_hub.domain import (
    AttributionContext,
    AuthType,
    CanonicalMessage,
    ChatRequest,
    CredentialStatus,
    HostingType,
    ModelCapability,
    ModelCategory,
    ModelGatewayError,
    ModelHubAdminStore,
    ModerationRequest,
    RerankRequest,
    ResourceStatus,
    RouteDecisionTrace,
    SovereigntyViolationError,
    SpeechSynthesizeRequest,
    UsagePurpose,
)
from app.model_hub.domain.ports import (
    CredentialHealth,
    EndpointHealth,
    ModelHubManageStore,
    RowMeta,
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
from app.model_hub.execution import pin_channel
from app.model_hub.gateway import ModelGateway
from app.model_hub.manage_repo import SqlAlchemyManageStore
from app.model_hub.resources import grant_everyone_use
from app.model_hub.routing import extract_self_hosted_allowed_hosts
from app.model_hub.routing.key_pool import effective_credential_status
from app.model_hub.schemas import (
    MAX_INDEXABLE_DIMS,
    MIN_SPACE_DIMS,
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
from app.model_hub.usage_recorder import UsageFailureRecorder

logger = logging.getLogger("app.model_hub.admin")

# PostgreSQL unique_violation：并发建同名时先查没查到，插入撞上唯一约束
_UNIQUE_VIOLATION = "23505"
_PROBE_MAX_OUTPUT_TOKENS = 16
_PROBE_PREVIEW_CHARS = 80
_PROBE_UNSUPPORTED = "该类别暂不支持连通测试"
_MS_PER_SECOND = 1000.0
# 经网关调上游的探针：成功行由网关记，失败行由 UsageFailureRecorder 记；只验鉴权的不计量
_METERED_PROBES = frozenset(
    {
        ModelCategory.LLM,
        ModelCategory.EMBEDDING,
        ModelCategory.RERANK,
        ModelCategory.MODERATION,
        ModelCategory.SPEECH_TTS,
    }
)

type ProbeFn = Callable[[ModelSnapshot, ProviderSnapshot], Awaitable[ConnectivityTestOut]]


def _bad_request(code: str, title: str, detail: str) -> AppError:
    return AppError(status_code=HTTPStatus.BAD_REQUEST, code=code, title=title, detail=detail)


def _conflict(code: str, title: str, detail: str) -> AppError:
    return AppError(status_code=HTTPStatus.CONFLICT, code=code, title=title, detail=detail)


def _is_unique_violation(exc: IntegrityError) -> bool:
    """只把唯一约束冲突当重名；外键等其他约束错误照常抛出。"""
    return getattr(exc.orig, "sqlstate", None) == _UNIQUE_VIOLATION


def _space_name_conflict(name: str) -> AppError:
    return _conflict("MODEL_SPACE_NAME_CONFLICT", "向量空间名称已存在", f"向量空间 {name} 已存在")


def _route_alias_conflict(alias: str) -> AppError:
    return _conflict(
        "MODEL_ROUTE_ALIAS_CONFLICT", "模型路由别名已存在", f"路由别名 {alias} 已被占用"
    )


def _has_custom_headers(headers: dict[str, str] | None) -> bool:
    return any(name.strip() and value.strip() for name, value in (headers or {}).items())


def _ensure_auth_config(auth_type: AuthType, custom_headers: dict[str, str] | None) -> None:
    """拦下建出来也调不通的鉴权配置。"""
    if auth_type == AuthType.MTLS:
        # 建上游连接时从不带客户端证书，mtls 供应商建出来调不通
        raise _bad_request(
            "MODEL_AUTH_TYPE_UNSUPPORTED", "暂不支持 mTLS 鉴权", "请改用其他鉴权方式"
        )
    if auth_type == AuthType.CUSTOM_HEADERS and not _has_custom_headers(custom_headers):
        raise _bad_request(
            "MODEL_CUSTOM_HEADERS_REQUIRED",
            "自定义请求头鉴权缺少请求头",
            "custom_headers 至少要有一个名称和值都不为空的请求头",
        )


def _upgrade_target_issue(target: ModelSnapshot | None, *, need_vision: bool) -> str | None:
    if target is None:
        return "不存在"
    if target.category != ModelCategory.LLM:
        return f"类别为 {target.category.value}，不是对话模型"
    if need_vision and ModelCapability.VISION not in target.capabilities:
        return "没有视觉能力"
    return None


def _probe_dims(model: ModelSnapshot) -> int | None:
    """default_params 里配了维度才传；没配就不传，让模型按原生维度返回。"""
    raw = model.default_params.get("dims")
    if isinstance(raw, str) and raw.strip().isdigit():
        raw = int(raw)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return None
    return raw


def _probe_attr(provider: ProviderSnapshot) -> AttributionContext:
    return AttributionContext(
        max_data_residency=provider.data_residency, purpose=UsagePurpose.CONNECTIVITY_TEST
    )


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * _MS_PER_SECOND, 2)


def _probe_ok(
    model: ModelSnapshot, latency_ms: float, detail: str, route: RouteDecisionTrace
) -> ConnectivityTestOut:
    """credential_id、endpoint_url 取自实际执行的那次调用。"""
    return ConnectivityTestOut(
        ok=True,
        model_id=model.id,
        category=model.category,
        latency_ms=latency_ms,
        detail=detail,
        credential_id=route.credential_id,
        endpoint_url=route.endpoint_url,
    )


def _probe_failed(model: ModelSnapshot, latency_ms: float, detail: str) -> ConnectivityTestOut:
    return ConnectivityTestOut(
        ok=False, model_id=model.id, category=model.category, latency_ms=latency_ms, detail=detail
    )


def mask_secret_prefix(raw_key: str) -> str:
    """生成用于后台展示的安全脱敏前缀（绝不泄露完整明文密钥）。"""
    cleaned = raw_key.strip()
    if len(cleaned) <= 3:
        return "***"
    if len(cleaned) <= 8:
        return f"{cleaned[:2]}***"
    return f"{cleaned[:5]}...{cleaned[-3:]}"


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
        default_rate_limits=dict(preset.default_rate_limits),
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


def credential_to_out(
    snap: CredentialSnapshot, health: CredentialHealth | None = None
) -> CredentialOut:
    """health 来自 ModelHubManageStore；没有数据库的装配里按「无失败」显示。"""
    seen = health or CredentialHealth()
    return CredentialOut(
        id=snap.id,
        provider_id=snap.provider_id,
        label=snap.label,
        secret_prefix=snap.secret_prefix,
        weight=snap.weight,
        priority=snap.priority,
        # 冷却、额度用尽过了截止时刻就显示 enabled；只在读取时算，不写库
        status=effective_credential_status(snap),
        cooldown_until=snap.cooldown_until,
        consecutive_failures=seen.consecutive_failures,
        last_error=seen.last_error,
    )


def endpoint_to_out(snap: EndpointSnapshot, health: EndpointHealth | None = None) -> EndpointOut:
    seen = health or EndpointHealth()
    return EndpointOut(
        id=snap.id,
        provider_id=snap.provider_id,
        name=snap.name,
        base_url=snap.base_url,
        max_concurrency=snap.max_concurrency,
        weight=snap.weight,
        status=snap.status,
        last_latency_ms=seen.last_latency_ms,
        last_checked_at=seen.last_checked_at,
        last_error=seen.last_error,
    )


def provider_to_out(
    snap: ProviderSnapshot,
    cipher: EnvelopeCipher,
    *,
    credential_health: Mapping[str, CredentialHealth] | None = None,
    endpoint_health: Mapping[str, EndpointHealth] | None = None,
) -> ProviderOut:
    """自定义请求头只解出名称回显，值不出接口。"""
    creds = credential_health or {}
    eps = endpoint_health or {}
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
        credentials=[credential_to_out(c, creds.get(c.id)) for c in snap.credentials],
        endpoints=[endpoint_to_out(e, eps.get(e.id)) for e in snap.endpoints],
        custom_header_names=(
            sorted(
                loads(cipher.decrypt(snap.custom_headers_enc, aad=f"provider_headers:{snap.id}"))
            )
            if snap.custom_headers_enc
            else []
        ),
    )


def model_to_out(
    snap: ModelSnapshot, *, provider_name: str, meta: RowMeta | None = None
) -> ModelOut:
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
        provider_name=provider_name,
        updated_at=meta.updated_at if meta is not None else None,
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


def route_to_out(snap: RouteGroupSnapshot, meta: RowMeta | None = None) -> ModelRouteOut:
    return ModelRouteOut(
        id=snap.id,
        alias=snap.alias,
        category=snap.category,
        primary_model_id=snap.primary_model_id,
        economy_model_id=snap.economy_model_id,
        fallback_model_ids=list(snap.fallback_model_ids),
        max_data_residency=snap.max_data_residency,
        status=snap.status,
        description=meta.description if meta is not None else None,
        updated_at=meta.updated_at if meta is not None else None,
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
        auth_probe_transport: httpx.AsyncBaseTransport | None = None,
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
        # 列表与新建的返回要带快照里没有的展示字段（失败计数、节点健康、更新时间），从管理端口读；
        # 只有真实数据库会话才有，内存存储的装配里这些字段取默认值
        self._manage: ModelHubManageStore | None = (
            SqlAlchemyManageStore(audit_session)
            if isinstance(audit_session, AsyncSession)
            else None
        )
        self._recorder = UsageFailureRecorder(store, telemetry=gateway.telemetry)
        # 鉴权探针不经执行内核，出网约束单独带上；transport 只给测试注入假上游
        self._auth_probe = AuthProbeOptions(
            allowed_cidrs=self._allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
            resolver=host_resolver,
            transport=auth_probe_transport,
        )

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

    def _validate_credential_secret(
        self, raw_key: str, *, auth_type: AuthType, is_self_hosted: bool
    ) -> None:
        validate_credential_secret(
            raw_key,
            auth_type=auth_type,
            is_self_hosted=is_self_hosted,
            allowed_cidrs=self._allowed_cidrs,
            require_explicit_cidr=self._require_explicit_cidr,
            resolver=self._host_resolver,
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
        _ensure_auth_config(eff_auth_type, payload.custom_headers)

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
                self._validate_credential_secret(
                    raw_key, auth_type=eff_auth_type, is_self_hosted=is_self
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
            # 没填限流就用预设的默认值（如百度 AIP 的 QPS 上限），免得上游频繁 429
            rate_limits=dict(payload.rate_limits or preset.default_rate_limits),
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
        return provider_to_out(saved, self._cipher)

    async def list_providers(self) -> list[ProviderOut]:
        rows = await self._store.list_providers()
        cred_health: dict[str, CredentialHealth] = {}
        ep_health: dict[str, EndpointHealth] = {}
        if self._manage is not None:
            cred_ids = [c.id for r in rows for c in r.credentials]
            cred_health = await self._manage.load_credential_health(cred_ids)
            ep_health = await self._manage.load_endpoint_health(
                [e.id for r in rows for e in r.endpoints]
            )
        return [
            provider_to_out(
                r, self._cipher, credential_health=cred_health, endpoint_health=ep_health
            )
            for r in rows
        ]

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
        self._validate_credential_secret(
            raw_key,
            auth_type=provider.auth_type,
            is_self_hosted=provider.hosting_type == HostingType.SELF_HOSTED,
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
        return credential_to_out(saved)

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
        return endpoint_to_out(saved)

    async def _ensure_model_creatable(self, payload: ModelCreateIn) -> None:
        """同一供应商下不重名，升级目标存在且是对话模型；视觉升级目标还要有视觉能力。"""
        model_name = payload.model_name.strip()
        # 不同供应商下同名是跨渠道容灾，允许；同一供应商下同名就是重复登记
        existing = await self._store.list_models()
        if any(
            m.provider_id == payload.provider_id and m.model_name == model_name for m in existing
        ):
            raise _conflict(
                "MODEL_NAME_CONFLICT",
                "该供应商下已有同名模型",
                f"供应商 {payload.provider_id} 下已登记模型 {model_name}",
            )
        refs = (
            (payload.long_context_upgrade_model_id, False),
            (payload.vision_upgrade_model_id, True),
        )
        targets = await self._store.get_models_by_ids([ref for ref, _ in refs if ref])
        for ref, need_vision in refs:
            issue = (
                _upgrade_target_issue(targets.get(ref), need_vision=need_vision) if ref else None
            )
            if issue is not None:
                raise _bad_request(
                    "MODEL_UPGRADE_TARGET_INVALID", "升级目标模型无效", f"升级目标 {ref} {issue}"
                )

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
        await self._ensure_model_creatable(payload)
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
            # PricingConfigIn 与 ModelPricingSpec 字段一一对应
            pricing=ModelPricingSpec(**payload.pricing.model_dump()),
            rate_limits=dict(payload.rate_limits),
            long_context_upgrade_model_id=payload.long_context_upgrade_model_id,
            vision_upgrade_model_id=payload.vision_upgrade_model_id,
            protocol_override=payload.protocol_override,
            api_options=dict(payload.api_options),
            status=ResourceStatus.ENABLED,
        )
        saved = await self._store.create_model(model)
        default_grant = await grant_everyone_use(self._audit_session, saved.id, granted_by=actor_id)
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
                "default_grant": default_grant,
            },
            client_ip=client_ip,
        )
        meta = await self._manage.load_model_meta([saved.id]) if self._manage else {}
        return model_to_out(saved, provider_name=provider.name, meta=meta.get(saved.id))

    async def list_models(self, *, category: ModelCategory | None = None) -> list[ModelOut]:
        rows = await self._store.list_models(category=category.value if category else None)
        providers = await self._store.get_providers_by_ids([r.provider_id for r in rows])
        names = {pid: p.name for pid, p in providers.items()}
        meta = await self._manage.load_model_meta([r.id for r in rows]) if self._manage else {}
        return [
            model_to_out(
                r, provider_name=names.get(r.provider_id, r.provider_id), meta=meta.get(r.id)
            )
            for r in rows
        ]

    async def _insert_embedding_space(
        self, payload: EmbeddingSpaceCreateIn, dims: int
    ) -> EmbeddingSpaceSnapshot:
        """先查重名；并发建同名时先查都没查到，再由唯一约束兜住，同样返回 409。"""
        name = payload.name.strip()
        spaces = await self._store.list_embedding_spaces()
        if any(space.name == name for space in spaces):
            raise _space_name_conflict(name)
        try:
            return await self._store.create_embedding_space(
                name=name,
                model_id=payload.model_id,
                model_version=payload.model_version.strip(),
                dims=dims,
                input_format=payload.input_format,
                vector_type=payload.vector_type,
            )
        except IntegrityError as exc:
            if not _is_unique_violation(exc):
                raise
            raise _space_name_conflict(name) from exc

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

        dims = payload.dims
        if dims is None:
            # 不填维度：不带维度发一次探针，按模型实际返回的维度建；探测失败照原错误返回
            attr = AttributionContext(purpose=UsagePurpose.CONNECTIVITY_TEST)
            probed = await self._recorder.guard(
                self._gateway.probe_embedding_model(model.id, dims=None, attribution=attr),
                category=ModelCategory.EMBEDDING,
                requested_target=model.id,
                attribution=attr,
            )
            dims = probed[0]
            limit = MAX_INDEXABLE_DIMS[payload.vector_type]
            if not MIN_SPACE_DIMS <= dims <= limit:
                raise _bad_request(
                    "MODEL_SPACE_DIMS_UNSUPPORTED",
                    "探测到的向量维度建不了索引",
                    f"模型返回 {dims} 维，{payload.vector_type} 支持 {MIN_SPACE_DIMS}–{limit} 维",
                )
        saved = await self._insert_embedding_space(payload, dims)
        await self._audit(
            actor_id=actor_id,
            action="model_hub.embedding_space.create",
            resource_type="embedding_space",
            resource_id=str(saved.id),
            summary={
                "name": saved.name,
                "model_id": saved.model_id,
                "dims": saved.dims,
                "dims_probed": payload.dims is None,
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
        if payload.category == ModelCategory.EMBEDDING:
            # 向量化只认向量空间，不经路由别名；建了也没有调用方会用
            raise _bad_request(
                "MODEL_ROUTE_CATEGORY_UNSUPPORTED",
                "向量模型不支持路由别名",
                "向量化按向量空间调用，请改建向量空间",
            )
        existing = await self._store.get_route_by_alias(payload.alias)
        if existing is not None:
            raise _route_alias_conflict(payload.alias)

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
        try:
            saved = await self._store.create_route(route, description=payload.description)
        except IntegrityError as exc:
            # 并发建同一别名：先查都没查到，插入撞上唯一约束
            if not _is_unique_violation(exc):
                raise
            raise _route_alias_conflict(payload.alias) from exc
        default_grant = await grant_everyone_use(self._audit_session, saved.id, granted_by=actor_id)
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
                "default_grant": default_grant,
            },
            client_ip=client_ip,
        )
        meta = await self._manage.load_route_meta([saved.id]) if self._manage else {}
        return route_to_out(saved, meta.get(saved.id, RowMeta(description=payload.description)))

    async def list_routes(self) -> list[ModelRouteOut]:
        rows = await self._store.list_routes()
        meta = await self._manage.load_route_meta([r.id for r in rows]) if self._manage else {}
        return [route_to_out(r, meta.get(r.id)) for r in rows]

    async def test_model_connectivity(
        self, model_id: str, *, actor_id: str = "system", client_ip: str | None = None
    ) -> ConnectivityTestOut:
        """对指定模型发起真实最小开销探针，只走它自己这条渠道（本供应商下的这个模型）。

        同名的其他渠道、备用链、升级模型都不参与，返回的凭据与地址就是实际调用的那一条。
        成功、失败都写审计 model_hub.model.test。
        """
        model = await self._store.get_model(model_id)
        if model is None:
            raise AppError(
                status_code=HTTPStatus.NOT_FOUND,
                code="MODEL_NOT_FOUND",
                title="待测试的模型不存在",
                detail=f"找不到模型 model_id={model_id}",
            )
        provider = await self._store.get_provider(model.provider_id)
        if provider is None:
            raise AppError(
                status_code=HTTPStatus.NOT_FOUND,
                code="PROVIDER_NOT_FOUND",
                title="模型关联的供应商不存在",
                detail=f"找不到供应商 provider_id={model.provider_id}",
            )

        started = time.perf_counter()
        call = self._probe_for(model.category)(model, provider)
        if model.category in _METERED_PROBES:
            call = self._recorder.guard(
                call,
                category=model.category,
                requested_target=model.id,
                attribution=_probe_attr(provider),
            )
        try:
            with pin_channel(model.id):
                result = await call
        except ModelGatewayError as exc:
            logger.warning(
                "Connectivity test failed model_id=%s code=%s upstream_detail=%r",
                model.id,
                exc.code,
                exc.upstream_detail,
            )
            detail = f"[{exc.code}] {exc.detail or exc.title}"
            result = _probe_failed(model, _elapsed_ms(started), detail)
        await self._audit(
            actor_id=actor_id,
            action="model_hub.model.test",
            resource_type="model",
            resource_id=model.id,
            summary={"ok": result.ok, "category": model.category.value},
            client_ip=client_ip,
        )
        return result

    def _probe_for(self, category: ModelCategory) -> ProbeFn:
        probes: dict[ModelCategory, ProbeFn] = {
            ModelCategory.LLM: self._probe_chat,
            ModelCategory.EMBEDDING: self._probe_embedding,
            ModelCategory.RERANK: self._probe_rerank,
            ModelCategory.MODERATION: self._probe_moderation,
            ModelCategory.SPEECH_TTS: self._probe_tts,
        }
        # 文档解析、语音识别、生图调一次就计费，只做不花钱的鉴权检查
        return probes.get(category, self._probe_auth_only)

    async def _probe_chat(
        self, model: ModelSnapshot, provider: ProviderSnapshot
    ) -> ConnectivityTestOut:
        resp = await self._gateway.chat(
            ChatRequest(
                model_or_route=model.id,
                messages=(CanonicalMessage.user("ping"),),
                max_output_tokens=_PROBE_MAX_OUTPUT_TOKENS,
                temperature=0.0,
                attribution=_probe_attr(provider),
            )
        )
        preview = resp.text.strip()[:_PROBE_PREVIEW_CHARS] or "<ok>"
        return _probe_ok(model, resp.latency_ms, f"对话探针响应正常: {preview}", resp.route_trace)

    async def _probe_embedding(
        self, model: ModelSnapshot, provider: ProviderSnapshot
    ) -> ConnectivityTestOut:
        _ = provider
        dims, latency_ms, cred_id, endpoint_url = await self._gateway.probe_embedding_model(
            model.id, dims=_probe_dims(model)
        )
        return ConnectivityTestOut(
            ok=True,
            model_id=model.id,
            category=model.category,
            latency_ms=latency_ms,
            detail=f"向量化探针响应正常，实际返回向量维度: {dims}",
            credential_id=cred_id,
            endpoint_url=endpoint_url,
        )

    async def _probe_rerank(
        self, model: ModelSnapshot, provider: ProviderSnapshot
    ) -> ConnectivityTestOut:
        resp = await self._gateway.rerank(
            RerankRequest(
                model_or_route=model.id,
                query="ping",
                documents=("ping",),
                top_n=1,
                attribution=_probe_attr(provider),
            )
        )
        detail = f"重排探针响应正常，返回条目数: {len(resp.items)}"
        return _probe_ok(model, resp.latency_ms, detail, resp.route_trace)

    async def _probe_moderation(
        self, model: ModelSnapshot, provider: ProviderSnapshot
    ) -> ConnectivityTestOut:
        resp = await self._gateway.moderate(
            ModerationRequest(
                model_or_route=model.id, text="ping", attribution=_probe_attr(provider)
            )
        )
        detail = f"安全审核探针响应正常 (flagged={resp.flagged})"
        return _probe_ok(model, resp.latency_ms, detail, resp.route_trace)

    async def _probe_tts(
        self, model: ModelSnapshot, provider: ProviderSnapshot
    ) -> ConnectivityTestOut:
        resp = await self._gateway.synthesize(
            SpeechSynthesizeRequest(
                model_or_route=model.id, text="ping", attribution=_probe_attr(provider)
            )
        )
        detail = f"语音合成探针响应正常 ({len(resp.audio_bytes)}B)"
        return _probe_ok(model, resp.latency_ms, detail, resp.route_trace)

    async def _probe_auth_only(
        self, model: ModelSnapshot, provider: ProviderSnapshot
    ) -> ConnectivityTestOut:
        """换一次令牌验证凭据，不调模型；做不了免费检查的如实返回失败，不报假成功。"""
        started = time.perf_counter()
        if not supports_auth_probe(provider.auth_type):
            return _probe_failed(model, _elapsed_ms(started), _PROBE_UNSUPPORTED)
        cred = pick_probe_credential(provider)
        if cred is None:
            return _probe_failed(model, _elapsed_ms(started), "没有可用凭据")
        secret = self._cipher.decrypt(cred.secret_enc, aad=f"provider_credential:{cred.id}")
        endpoint_url = await probe_credential_auth(provider, secret, self._auth_probe)
        return ConnectivityTestOut(
            ok=True,
            model_id=model.id,
            category=model.category,
            latency_ms=_elapsed_ms(started),
            detail="鉴权通过，未调用模型",
            credential_id=cred.id,
            endpoint_url=endpoint_url,
        )
