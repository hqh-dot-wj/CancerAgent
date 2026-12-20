"""model_hub 数据访问仓储层（仅限本模块 service.py 调用，负责 ORM 持久化与不可变领域快照转换）。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.model_hub.domain.enums import (
    AuthType,
    CredentialStatus,
    DataResidency,
    DialectKind,
    HostingType,
    ModelCapability,
    ModelCategory,
    ModelTier,
    ProtocolKind,
    ResourceStatus,
)
from app.model_hub.domain.ports import ModelCatalogStore, ModelHubAdminStore, UsageLogRecord
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    EmbeddingSpaceSnapshot,
    EndpointSnapshot,
    ModelPricingSpec,
    ModelSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)
from app.model_hub.tables import (
    EmbeddingSpaceTable,
    ModelRouteTable,
    ModelTable,
    ModelUsageLogTable,
    ProviderCredentialTable,
    ProviderEndpointTable,
    ProviderTable,
)

__all__ = [
    "CatalogSnapshotCache",
    "CachedModelHubStore",
    "ModelCatalogStore",
    "ModelHubAdminStore",
    "SqlAlchemyModelHubRepository",
]

logger = logging.getLogger("app.model_hub.repo")
CATALOG_INVALIDATE_CHANNEL = "mh:catalog:invalidate"


def to_credential_snapshot(row: ProviderCredentialTable) -> CredentialSnapshot:
    return CredentialSnapshot(
        id=row.id,
        provider_id=row.provider_id,
        label=row.label,
        secret_enc=row.secret_enc,
        secret_prefix=row.secret_prefix,
        weight=row.weight,
        priority=row.priority,
        status=CredentialStatus(row.status),
        cooldown_until=row.cooldown_until,
    )


def to_endpoint_snapshot(row: ProviderEndpointTable) -> EndpointSnapshot:
    return EndpointSnapshot(
        id=row.id,
        provider_id=row.provider_id,
        name=row.name,
        base_url=row.base_url,
        max_concurrency=row.max_concurrency,
        weight=row.weight,
        status=ResourceStatus(row.status),
    )


def to_provider_snapshot(
    row: ProviderTable,
    credentials: Sequence[ProviderCredentialTable],
    endpoints: Sequence[ProviderEndpointTable],
) -> ProviderSnapshot:
    return ProviderSnapshot(
        id=row.id,
        preset_key=row.preset_key,
        name=row.name,
        hosting_type=HostingType(row.hosting_type),
        data_residency=DataResidency(row.data_residency),
        chat_protocol=ProtocolKind(row.chat_protocol),
        embed_protocol=ProtocolKind(row.embed_protocol) if row.embed_protocol else None,
        rerank_protocol=ProtocolKind(row.rerank_protocol) if row.rerank_protocol else None,
        dialect=DialectKind(row.dialect),
        auth_type=AuthType(row.auth_type),
        base_url=row.base_url,
        rerank_url=row.rerank_url,
        proxy_url=row.proxy_url,
        custom_headers_enc=row.custom_headers_enc,
        rate_limits={str(k): int(v) for k, v in (row.rate_limits or {}).items()},
        embed_batch_limit=row.embed_batch_limit,
        status=ResourceStatus(row.status),
        credentials=tuple(to_credential_snapshot(c) for c in credentials),
        endpoints=tuple(to_endpoint_snapshot(e) for e in endpoints),
    )


def to_model_snapshot(row: ModelTable) -> ModelSnapshot:
    valid_caps = {c.value for c in ModelCapability}
    caps = frozenset(ModelCapability(c) for c in (row.capabilities or []) if c in valid_caps)
    return ModelSnapshot(
        id=row.id,
        provider_id=row.provider_id,
        category=ModelCategory(row.category),
        model_name=row.model_name,
        display_name=row.display_name,
        tier=ModelTier(row.tier),
        capabilities=caps,
        max_context_tokens=row.max_context_tokens,
        max_output_tokens=row.max_output_tokens,
        ttft_timeout_seconds=row.ttft_timeout_seconds,
        total_timeout_seconds=row.total_timeout_seconds,
        default_params=dict(row.default_params or {}),
        pricing=ModelPricingSpec.from_dict(row.pricing),
        rate_limits={str(k): int(v) for k, v in (row.rate_limits or {}).items()},
        long_context_upgrade_model_id=row.long_context_upgrade_model_id,
        vision_upgrade_model_id=row.vision_upgrade_model_id,
        protocol_override=(ProtocolKind(row.protocol_override) if row.protocol_override else None),
        api_options=dict(row.api_options or {}),
        status=ResourceStatus(row.status),
    )


def to_embedding_space_snapshot(row: EmbeddingSpaceTable) -> EmbeddingSpaceSnapshot:
    return EmbeddingSpaceSnapshot(
        id=row.id,
        name=row.name,
        model_id=row.model_id,
        model_version=row.model_version,
        dims=row.dims,
        input_format=row.input_format,
        vector_type=row.vector_type,
    )


def to_route_snapshot(row: ModelRouteTable) -> RouteGroupSnapshot:
    return RouteGroupSnapshot(
        id=row.id,
        alias=row.alias,
        category=ModelCategory(row.category),
        primary_model_id=row.primary_model_id,
        economy_model_id=row.economy_model_id,
        fallback_model_ids=tuple(str(m) for m in (row.fallback_model_ids or [])),
        max_data_residency=DataResidency(row.max_data_residency),
        status=ResourceStatus(row.status),
    )


class SqlAlchemyModelHubRepository:
    """基于 SQLAlchemy AsyncSession 的 model_hub 仓储实现。"""

    def __init__(
        self,
        session: AsyncSession,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self._session = session
        self._session_factory = session_factory

    async def _run_autonomous_write(
        self,
        fn: Callable[[AsyncSession], Awaitable[None]],
    ) -> None:
        """使用独立短事务提交计量流水与 Key 冷却状态，避免业务异常回滚导致记录丢失。"""
        if self._session_factory is None:
            await fn(self._session)
            return

        async with self._session_factory() as tx_session:
            try:
                await fn(tx_session)
                await tx_session.commit()
            except Exception:
                await tx_session.rollback()
                raise

    # --- 网关读取与状态回写接口 ---
    async def get_model(self, model_id: str) -> ModelSnapshot | None:
        row = await self._session.get(ModelTable, model_id)
        return to_model_snapshot(row) if row is not None else None

    async def get_models_by_ids(self, model_ids: Sequence[str]) -> dict[str, ModelSnapshot]:
        unique_ids = list(dict.fromkeys(mid for mid in model_ids if mid))
        if not unique_ids:
            return {}
        stmt = select(ModelTable).where(ModelTable.id.in_(unique_ids))
        rows = (await self._session.execute(stmt)).scalars().all()
        return {r.id: to_model_snapshot(r) for r in rows}

    async def list_models_by_name(
        self, model_name: str, category: ModelCategory
    ) -> list[ModelSnapshot]:
        stmt = select(ModelTable).where(
            ModelTable.model_name == model_name,
            ModelTable.category == category.value,
            ModelTable.status == ResourceStatus.ENABLED.value,
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [to_model_snapshot(r) for r in rows]

    async def get_provider(self, provider_id: str) -> ProviderSnapshot | None:
        stmt = (
            select(ProviderTable)
            .where(ProviderTable.id == provider_id)
            .options(
                selectinload(ProviderTable.credentials),
                selectinload(ProviderTable.endpoints),
            )
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None
        return to_provider_snapshot(row, row.credentials, row.endpoints)

    async def get_providers_by_ids(
        self, provider_ids: Sequence[str]
    ) -> dict[str, ProviderSnapshot]:
        unique_ids = list(dict.fromkeys(pid for pid in provider_ids if pid))
        if not unique_ids:
            return {}
        stmt = (
            select(ProviderTable)
            .where(ProviderTable.id.in_(unique_ids))
            .options(
                selectinload(ProviderTable.credentials),
                selectinload(ProviderTable.endpoints),
            )
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return {r.id: to_provider_snapshot(r, r.credentials, r.endpoints) for r in rows}

    async def get_route_by_alias(self, alias: str) -> RouteGroupSnapshot | None:
        stmt = select(ModelRouteTable).where(ModelRouteTable.alias == alias)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return to_route_snapshot(row) if row is not None else None

    async def get_embedding_space(self, space_id: int) -> EmbeddingSpaceSnapshot | None:
        row = await self._session.get(EmbeddingSpaceTable, space_id)
        return to_embedding_space_snapshot(row) if row is not None else None

    async def mark_credential_cooldown(
        self,
        credential_id: str,
        *,
        status: CredentialStatus,
        cooldown_until: datetime | None,
        error_message: str,
    ) -> None:
        async def _write(tx: AsyncSession) -> None:
            stmt = (
                update(ProviderCredentialTable)
                .where(ProviderCredentialTable.id == credential_id)
                .values(
                    status=status.value,
                    cooldown_until=cooldown_until,
                    consecutive_failures=ProviderCredentialTable.consecutive_failures + 1,
                    last_error=error_message[:500],
                )
            )
            await tx.execute(stmt)

        await self._run_autonomous_write(_write)

    async def record_usage(self, entry: UsageLogRecord) -> None:
        async def _write(tx: AsyncSession) -> None:
            tx.add(
                ModelUsageLogTable(
                    provider_id=entry.provider_id,
                    model_id=entry.model_id,
                    credential_id=entry.credential_id,
                    category=entry.category,
                    agent_id=entry.agent_id,
                    agent_version_id=entry.agent_version_id,
                    user_id=entry.user_id,
                    department_id=entry.department_id,
                    conversation_id=entry.conversation_id,
                    run_id=entry.run_id,
                    input_tokens=entry.input_tokens,
                    output_tokens=entry.output_tokens,
                    reasoning_tokens=entry.reasoning_tokens,
                    cached_input_tokens=entry.cached_input_tokens,
                    estimated_usage=entry.estimated_usage,
                    billing_unit=entry.billing_unit,
                    unit_quantity=entry.unit_quantity,
                    usage_metrics=dict(entry.usage_metrics),
                    cost_cny=entry.cost_cny,
                    ttft_ms=entry.ttft_ms,
                    latency_ms=entry.latency_ms,
                    transition=entry.transition,
                    transition_reason=entry.transition_reason,
                    status=entry.status,
                    error_code=entry.error_code,
                )
            )

        await self._run_autonomous_write(_write)

    # --- 后台管理 CRUD 接口（接收并返回纯领域快照，隔离 ORM 表定义） ---
    async def create_provider(self, provider: ProviderSnapshot) -> ProviderSnapshot:
        row = ProviderTable(
            id=provider.id,
            preset_key=provider.preset_key,
            name=provider.name,
            hosting_type=provider.hosting_type.value,
            data_residency=provider.data_residency.value,
            chat_protocol=provider.chat_protocol.value,
            embed_protocol=provider.embed_protocol.value if provider.embed_protocol else None,
            rerank_protocol=provider.rerank_protocol.value if provider.rerank_protocol else None,
            dialect=provider.dialect.value,
            auth_type=provider.auth_type.value,
            base_url=provider.base_url,
            rerank_url=provider.rerank_url,
            proxy_url=provider.proxy_url,
            custom_headers_enc=provider.custom_headers_enc,
            rate_limits=dict(provider.rate_limits),
            embed_batch_limit=provider.embed_batch_limit,
            status=provider.status.value,
        )
        self._session.add(row)
        # credentials / endpoints 关系是 viewonly，工作单元不知道子表依赖父表，
        # 同一次 flush 里可能先插子表行而违反外键；先把父行写进去。
        await self._session.flush()
        cred_rows: list[ProviderCredentialTable] = []
        for cred in provider.credentials:
            crow = ProviderCredentialTable(
                id=cred.id,
                provider_id=provider.id,
                label=cred.label,
                secret_enc=cred.secret_enc,
                secret_prefix=cred.secret_prefix,
                weight=cred.weight,
                priority=cred.priority,
                status=cred.status.value,
                cooldown_until=cred.cooldown_until,
            )
            self._session.add(crow)
            cred_rows.append(crow)
        ep_rows: list[ProviderEndpointTable] = []
        for ep in provider.endpoints:
            erow = ProviderEndpointTable(
                id=ep.id,
                provider_id=provider.id,
                name=ep.name,
                base_url=ep.base_url,
                max_concurrency=ep.max_concurrency,
                weight=ep.weight,
                status=ep.status.value,
            )
            self._session.add(erow)
            ep_rows.append(erow)
        await self._session.flush()
        return to_provider_snapshot(row, cred_rows, ep_rows)

    async def list_providers(self) -> list[ProviderSnapshot]:
        stmt = (
            select(ProviderTable)
            .order_by(ProviderTable.created_at)
            .options(
                selectinload(ProviderTable.credentials),
                selectinload(ProviderTable.endpoints),
            )
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [to_provider_snapshot(r, r.credentials, r.endpoints) for r in rows]

    async def add_credential(self, credential: CredentialSnapshot) -> CredentialSnapshot:
        row = ProviderCredentialTable(
            id=credential.id,
            provider_id=credential.provider_id,
            label=credential.label,
            secret_enc=credential.secret_enc,
            secret_prefix=credential.secret_prefix,
            weight=credential.weight,
            priority=credential.priority,
            status=credential.status.value,
            cooldown_until=credential.cooldown_until,
        )
        self._session.add(row)
        await self._session.flush()
        return to_credential_snapshot(row)

    async def add_endpoint(self, endpoint: EndpointSnapshot) -> EndpointSnapshot:
        row = ProviderEndpointTable(
            id=endpoint.id,
            provider_id=endpoint.provider_id,
            name=endpoint.name,
            base_url=endpoint.base_url,
            max_concurrency=endpoint.max_concurrency,
            weight=endpoint.weight,
            status=endpoint.status.value,
        )
        self._session.add(row)
        await self._session.flush()
        return to_endpoint_snapshot(row)

    async def create_model(self, model: ModelSnapshot) -> ModelSnapshot:
        pricing_dict = {
            "input_per_1m_cny": model.pricing.input_per_1m_cny,
            "output_per_1m_cny": model.pricing.output_per_1m_cny,
            "reasoning_per_1m_cny": model.pricing.reasoning_per_1m_cny,
            "cached_input_per_1m_cny": model.pricing.cached_input_per_1m_cny,
            "unit_price_cny": model.pricing.unit_price_cny,
            "unit_scale": model.pricing.unit_scale,
        }
        row = ModelTable(
            id=model.id,
            provider_id=model.provider_id,
            category=model.category.value,
            model_name=model.model_name,
            display_name=model.display_name,
            tier=model.tier.value,
            capabilities=sorted(c.value for c in model.capabilities),
            max_context_tokens=model.max_context_tokens,
            max_output_tokens=model.max_output_tokens,
            ttft_timeout_seconds=model.ttft_timeout_seconds,
            total_timeout_seconds=model.total_timeout_seconds,
            default_params=dict(model.default_params),
            pricing=pricing_dict,
            rate_limits=dict(model.rate_limits),
            long_context_upgrade_model_id=model.long_context_upgrade_model_id,
            vision_upgrade_model_id=model.vision_upgrade_model_id,
            protocol_override=(model.protocol_override.value if model.protocol_override else None),
            api_options=dict(model.api_options),
            status=model.status.value,
        )
        self._session.add(row)
        await self._session.flush()
        return to_model_snapshot(row)

    async def list_models(self, *, category: str | None = None) -> list[ModelSnapshot]:
        stmt = select(ModelTable).order_by(ModelTable.created_at)
        if category:
            stmt = stmt.where(ModelTable.category == category)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [to_model_snapshot(r) for r in rows]

    async def create_embedding_space(
        self,
        *,
        name: str,
        model_id: str,
        model_version: str,
        dims: int,
        input_format: str,
        vector_type: str,
    ) -> EmbeddingSpaceSnapshot:
        row = EmbeddingSpaceTable(
            name=name,
            model_id=model_id,
            model_version=model_version,
            dims=dims,
            input_format=input_format,
            vector_type=vector_type,
        )
        self._session.add(row)
        await self._session.flush()
        return to_embedding_space_snapshot(row)

    async def list_embedding_spaces(self) -> list[EmbeddingSpaceSnapshot]:
        rows = (
            (
                await self._session.execute(
                    select(EmbeddingSpaceTable).order_by(EmbeddingSpaceTable.id)
                )
            )
            .scalars()
            .all()
        )
        return [to_embedding_space_snapshot(r) for r in rows]

    async def create_route(
        self,
        route: RouteGroupSnapshot,
        *,
        description: str | None = None,
    ) -> RouteGroupSnapshot:
        row = ModelRouteTable(
            id=route.id,
            alias=route.alias,
            category=route.category.value,
            primary_model_id=route.primary_model_id,
            economy_model_id=route.economy_model_id,
            fallback_model_ids=list(route.fallback_model_ids),
            max_data_residency=route.max_data_residency.value,
            description=description,
            status=route.status.value,
        )
        self._session.add(row)
        await self._session.flush()
        return to_route_snapshot(row)

    async def list_routes(self) -> list[RouteGroupSnapshot]:
        rows = (
            (await self._session.execute(select(ModelRouteTable).order_by(ModelRouteTable.alias)))
            .scalars()
            .all()
        )
        return [to_route_snapshot(r) for r in rows]


class CatalogSnapshotCache:
    """进程内短时 TTL 目录快照缓存（支持 Redis Pub/Sub 跨实例精准失效）。"""

    def __init__(
        self,
        *,
        ttl_seconds: float = 5.0,
        redis_client: Any | None = None,
    ) -> None:
        self._ttl = max(0.5, ttl_seconds)
        self._redis = redis_client
        self._models: dict[str, tuple[float, ModelSnapshot | None]] = {}
        self._providers: dict[str, tuple[float, ProviderSnapshot | None]] = {}
        self._routes: dict[str, tuple[float, RouteGroupSnapshot | None]] = {}
        self._spaces: dict[int, tuple[float, EmbeddingSpaceSnapshot | None]] = {}
        self._models_by_name: dict[tuple[str, str], tuple[float, list[ModelSnapshot]]] = {}

    def _is_fresh(self, exp: float) -> bool:
        return exp > time.monotonic()

    def clear_local(self, scope: str = "all") -> None:
        if scope in {"all", "models"}:
            self._models.clear()
            self._models_by_name.clear()
        if scope in {"all", "providers"}:
            self._providers.clear()
        if scope in {"all", "routes"}:
            self._routes.clear()
        if scope in {"all", "spaces"}:
            self._spaces.clear()

    async def invalidate(self, scope: str = "all") -> None:
        self.clear_local(scope)
        if self._redis is not None and hasattr(self._redis, "publish"):
            try:
                await self._redis.publish(CATALOG_INVALIDATE_CHANNEL, scope)
            except Exception as exc:
                logger.warning("Failed to publish catalog invalidation scope=%s: %s", scope, exc)

    async def run_invalidation_listener(self, redis_client: Any) -> None:
        """后台监听 Redis Pub/Sub 失效消息，实现多实例目录快照秒级同步清除。"""
        while True:
            pubsub = redis_client.pubsub()
            try:
                await pubsub.subscribe(CATALOG_INVALIDATE_CHANNEL)
                async for message in pubsub.listen():
                    if message.get("type") == "message":
                        raw = message.get("data", "all")
                        scope = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                        self.clear_local(scope or "all")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Catalog Pub/Sub listener error (reconnecting in 2s): %s", exc)
                await asyncio.sleep(2.0)
            finally:
                with contextlib.suppress(Exception):
                    await pubsub.aclose()


class CachedModelHubStore:
    """为底层 ModelHubAdminStore 叠加进程内短时目录快照缓存的装饰器实现。"""

    def __init__(self, inner: ModelHubAdminStore, cache: CatalogSnapshotCache) -> None:
        self._inner = inner
        self._cache = cache

    async def get_model(self, model_id: str) -> ModelSnapshot | None:
        hit = self._cache._models.get(model_id)
        if hit is not None and self._cache._is_fresh(hit[0]):
            return hit[1]
        val = await self._inner.get_model(model_id)
        self._cache._models[model_id] = (time.monotonic() + self._cache._ttl, val)
        return val

    async def get_models_by_ids(self, model_ids: Sequence[str]) -> dict[str, ModelSnapshot]:
        result: dict[str, ModelSnapshot] = {}
        missing: list[str] = []
        for mid in dict.fromkeys(model_ids):
            if not mid:
                continue
            hit = self._cache._models.get(mid)
            if hit is not None and self._cache._is_fresh(hit[0]):
                if hit[1] is not None:
                    result[mid] = hit[1]
            else:
                missing.append(mid)
        if missing:
            fetched = await self._inner.get_models_by_ids(missing)
            exp = time.monotonic() + self._cache._ttl
            for mid in missing:
                snap = fetched.get(mid)
                self._cache._models[mid] = (exp, snap)
                if snap is not None:
                    result[mid] = snap
        return result

    async def list_models_by_name(
        self, model_name: str, category: ModelCategory
    ) -> list[ModelSnapshot]:
        key = (model_name, category.value)
        hit = self._cache._models_by_name.get(key)
        if hit is not None and self._cache._is_fresh(hit[0]):
            return list(hit[1])
        vals = await self._inner.list_models_by_name(model_name, category)
        exp = time.monotonic() + self._cache._ttl
        self._cache._models_by_name[key] = (exp, list(vals))
        for m in vals:
            self._cache._models[m.id] = (exp, m)
        return vals

    async def get_provider(self, provider_id: str) -> ProviderSnapshot | None:
        hit = self._cache._providers.get(provider_id)
        if hit is not None and self._cache._is_fresh(hit[0]):
            return hit[1]
        val = await self._inner.get_provider(provider_id)
        self._cache._providers[provider_id] = (time.monotonic() + self._cache._ttl, val)
        return val

    async def get_providers_by_ids(
        self, provider_ids: Sequence[str]
    ) -> dict[str, ProviderSnapshot]:
        result: dict[str, ProviderSnapshot] = {}
        missing: list[str] = []
        for pid in dict.fromkeys(provider_ids):
            if not pid:
                continue
            hit = self._cache._providers.get(pid)
            if hit is not None and self._cache._is_fresh(hit[0]):
                if hit[1] is not None:
                    result[pid] = hit[1]
            else:
                missing.append(pid)
        if missing:
            fetched = await self._inner.get_providers_by_ids(missing)
            exp = time.monotonic() + self._cache._ttl
            for pid in missing:
                snap = fetched.get(pid)
                self._cache._providers[pid] = (exp, snap)
                if snap is not None:
                    result[pid] = snap
        return result

    async def get_route_by_alias(self, alias: str) -> RouteGroupSnapshot | None:
        hit = self._cache._routes.get(alias)
        if hit is not None and self._cache._is_fresh(hit[0]):
            return hit[1]
        val = await self._inner.get_route_by_alias(alias)
        self._cache._routes[alias] = (time.monotonic() + self._cache._ttl, val)
        return val

    async def get_embedding_space(self, space_id: int) -> EmbeddingSpaceSnapshot | None:
        hit = self._cache._spaces.get(space_id)
        if hit is not None and self._cache._is_fresh(hit[0]):
            return hit[1]
        val = await self._inner.get_embedding_space(space_id)
        self._cache._spaces[space_id] = (time.monotonic() + self._cache._ttl, val)
        return val

    async def mark_credential_cooldown(
        self,
        credential_id: str,
        *,
        status: CredentialStatus,
        cooldown_until: datetime | None,
        error_message: str,
    ) -> None:
        await self._inner.mark_credential_cooldown(
            credential_id,
            status=status,
            cooldown_until=cooldown_until,
            error_message=error_message,
        )
        await self._cache.invalidate("providers")

    async def record_usage(self, entry: UsageLogRecord) -> None:
        await self._inner.record_usage(entry)

    async def create_provider(self, provider: ProviderSnapshot) -> ProviderSnapshot:
        saved = await self._inner.create_provider(provider)
        await self._cache.invalidate("providers")
        return saved

    async def list_providers(self) -> list[ProviderSnapshot]:
        return await self._inner.list_providers()

    async def add_credential(self, credential: CredentialSnapshot) -> CredentialSnapshot:
        saved = await self._inner.add_credential(credential)
        await self._cache.invalidate("providers")
        return saved

    async def add_endpoint(self, endpoint: EndpointSnapshot) -> EndpointSnapshot:
        saved = await self._inner.add_endpoint(endpoint)
        await self._cache.invalidate("providers")
        return saved

    async def create_model(self, model: ModelSnapshot) -> ModelSnapshot:
        saved = await self._inner.create_model(model)
        await self._cache.invalidate("models")
        return saved

    async def list_models(self, *, category: str | None = None) -> list[ModelSnapshot]:
        return await self._inner.list_models(category=category)

    async def create_embedding_space(
        self,
        *,
        name: str,
        model_id: str,
        model_version: str,
        dims: int,
        input_format: str,
        vector_type: str,
    ) -> EmbeddingSpaceSnapshot:
        saved = await self._inner.create_embedding_space(
            name=name,
            model_id=model_id,
            model_version=model_version,
            dims=dims,
            input_format=input_format,
            vector_type=vector_type,
        )
        await self._cache.invalidate("spaces")
        return saved

    async def list_embedding_spaces(self) -> list[EmbeddingSpaceSnapshot]:
        return await self._inner.list_embedding_spaces()

    async def create_route(
        self,
        route: RouteGroupSnapshot,
        *,
        description: str | None = None,
    ) -> RouteGroupSnapshot:
        saved = await self._inner.create_route(route, description=description)
        await self._cache.invalidate("routes")
        return saved

    async def list_routes(self) -> list[RouteGroupSnapshot]:
        return await self._inner.list_routes()
