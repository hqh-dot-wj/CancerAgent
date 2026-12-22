"""管理面的修改、启停、删除与内部引用查询（ModelHubManageStore 的 SQLAlchemy 实现）。

docs/design/model-hub-v2.md 第 6 节。写在请求会话上（和审计同一事务），写完经 CatalogInvalidator
让目录快照缓存失效；和 repo.py 同层、不互相 import，所以 ORM 行转快照在这里另写一份。

改行一律取 ORM 对象改属性再 flush，不用批量 UPDATE：同一会话里 repo 读到的是同一个对象，
改完立刻读就是新值，updated_at 的 onupdate 也照常生效。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy import Select, Text, or_, select
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.ext.asyncio import AsyncSession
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
from app.model_hub.domain.ports import (
    CatalogInvalidator,
    CredentialHealth,
    EndpointHealth,
    RowMeta,
)
from app.model_hub.domain.references import ExternalReference, ReferenceKind, ReferenceQuery
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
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
    ProviderCredentialTable,
    ProviderEndpointTable,
    ProviderTable,
)

__all__ = ["SqlAlchemyManageStore"]

_PROVIDERS = "providers"
_MODELS = "models"
_ROUTES = "routes"
# 和 repo.mark_credential_cooldown 一致：列宽 512，留点余量
_ERROR_MAX_CHARS = 500

_RESET_CREDENTIAL: dict[str, Any] = {
    "status": CredentialStatus.ENABLED.value,
    "consecutive_failures": 0,
    "cooldown_until": None,
}


# --- ORM 行转快照：和 repo.py 的同名转换一致 ---


def _credential(row: ProviderCredentialTable) -> CredentialSnapshot:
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


def _endpoint(row: ProviderEndpointTable) -> EndpointSnapshot:
    return EndpointSnapshot(
        id=row.id,
        provider_id=row.provider_id,
        name=row.name,
        base_url=row.base_url,
        max_concurrency=row.max_concurrency,
        weight=row.weight,
        status=ResourceStatus(row.status),
    )


def _provider(row: ProviderTable) -> ProviderSnapshot:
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
        credentials=tuple(_credential(c) for c in row.credentials),
        endpoints=tuple(_endpoint(e) for e in row.endpoints),
    )


def _model(row: ModelTable) -> ModelSnapshot:
    valid_caps = {c.value for c in ModelCapability}
    return ModelSnapshot(
        id=row.id,
        provider_id=row.provider_id,
        category=ModelCategory(row.category),
        model_name=row.model_name,
        display_name=row.display_name,
        tier=ModelTier(row.tier),
        capabilities=frozenset(
            ModelCapability(c) for c in (row.capabilities or []) if c in valid_caps
        ),
        max_context_tokens=row.max_context_tokens,
        max_output_tokens=row.max_output_tokens,
        ttft_timeout_seconds=row.ttft_timeout_seconds,
        total_timeout_seconds=row.total_timeout_seconds,
        default_params=dict(row.default_params or {}),
        pricing=ModelPricingSpec.from_dict(row.pricing),
        rate_limits={str(k): int(v) for k, v in (row.rate_limits or {}).items()},
        long_context_upgrade_model_id=row.long_context_upgrade_model_id,
        vision_upgrade_model_id=row.vision_upgrade_model_id,
        protocol_override=ProtocolKind(row.protocol_override) if row.protocol_override else None,
        api_options=dict(row.api_options or {}),
        status=ResourceStatus(row.status),
    )


def _route(row: ModelRouteTable) -> RouteGroupSnapshot:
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


# --- 内部引用 ---


def _unique(ids: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(i for i in ids if i))


def _route_refs(rows: Sequence[ModelRouteTable], wanted: frozenset[str]) -> list[ExternalReference]:
    """主模型、经济模型、备用链里引用了 wanted 中模型的地方，一处一条。"""
    refs: list[ExternalReference] = []
    for row in rows:
        fields = [
            ("primary_model_id", row.primary_model_id),
            ("economy_model_id", row.economy_model_id),
            *(("fallback_model_ids", str(m)) for m in row.fallback_model_ids or []),
        ]
        refs.extend(
            ExternalReference(ReferenceKind.ROUTE, row.id, row.alias, name, target)
            for name, target in fields
            if target in wanted
        )
    return refs


def _space_refs(rows: Sequence[EmbeddingSpaceTable]) -> list[ExternalReference]:
    return [
        ExternalReference(
            ReferenceKind.EMBEDDING_SPACE, str(row.id), row.name, "model_id", row.model_id
        )
        for row in rows
    ]


def _upgrade_refs(rows: Sequence[ModelTable], wanted: frozenset[str]) -> list[ExternalReference]:
    refs: list[ExternalReference] = []
    for row in rows:
        fields = (
            ("long_context_upgrade_model_id", row.long_context_upgrade_model_id),
            ("vision_upgrade_model_id", row.vision_upgrade_model_id),
        )
        refs.extend(
            ExternalReference(ReferenceKind.MODEL, row.id, row.display_name, name, target)
            for name, target in fields
            if target in wanted
        )
    return refs


class SqlAlchemyManageStore:
    """ModelHubManageStore 的实现；invalidator 为空时不做缓存失效（没有目录缓存的装配）。"""

    def __init__(
        self, session: AsyncSession, *, invalidator: CatalogInvalidator | None = None
    ) -> None:
        self._session = session
        self._invalidator = invalidator

    async def _invalidate(self, scope: str) -> None:
        if self._invalidator is not None:
            await self._invalidator.invalidate(scope)

    async def _rows[RowT](self, stmt: Select[RowT]) -> Sequence[RowT]:
        return (await self._session.execute(stmt)).scalars().all()

    async def _mutate[RowT, SnapT](
        self,
        row: RowT | None,
        values: Mapping[str, Any],
        convert: Callable[[RowT], SnapT],
        scope: str,
    ) -> SnapT | None:
        if row is None:
            return None
        for name, value in values.items():
            setattr(row, name, value)
        await self._session.flush()
        await self._invalidate(scope)
        return convert(row)

    async def _remove(self, row: object | None, scope: str) -> bool:
        if row is None:
            return False
        await self._session.delete(row)
        await self._session.flush()
        await self._invalidate(scope)
        return True

    async def _provider_row(self, provider_id: str) -> ProviderTable | None:
        # populate_existing：同一会话里先前读过的供应商，凭据、节点集合按库里现状重载
        stmt = (
            select(ProviderTable)
            .options(selectinload(ProviderTable.credentials), selectinload(ProviderTable.endpoints))
            .where(ProviderTable.id == provider_id)
            .execution_options(populate_existing=True)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    # --- 展示用的附加字段 ---

    async def load_credential_health(
        self, credential_ids: Sequence[str]
    ) -> dict[str, CredentialHealth]:
        ids = _unique(credential_ids)
        if not ids:
            return {}
        table = ProviderCredentialTable
        stmt = select(table.id, table.consecutive_failures, table.last_error).where(
            table.id.in_(ids)
        )
        rows = (await self._session.execute(stmt)).all()
        return {row.id: CredentialHealth(row.consecutive_failures, row.last_error) for row in rows}

    async def load_endpoint_health(self, endpoint_ids: Sequence[str]) -> dict[str, EndpointHealth]:
        ids = _unique(endpoint_ids)
        if not ids:
            return {}
        table = ProviderEndpointTable
        stmt = select(
            table.id, table.last_latency_ms, table.last_checked_at, table.last_error
        ).where(table.id.in_(ids))
        rows = (await self._session.execute(stmt)).all()
        return {
            row.id: EndpointHealth(row.last_latency_ms, row.last_checked_at, row.last_error)
            for row in rows
        }

    async def load_model_meta(self, model_ids: Sequence[str]) -> dict[str, RowMeta]:
        ids = _unique(model_ids)
        if not ids:
            return {}
        stmt = select(ModelTable.id, ModelTable.updated_at).where(ModelTable.id.in_(ids))
        rows = (await self._session.execute(stmt)).all()
        return {row.id: RowMeta(updated_at=row.updated_at) for row in rows}

    async def load_route_meta(self, route_ids: Sequence[str]) -> dict[str, RowMeta]:
        ids = _unique(route_ids)
        if not ids:
            return {}
        table = ModelRouteTable
        stmt = select(table.id, table.description, table.updated_at).where(table.id.in_(ids))
        rows = (await self._session.execute(stmt)).all()
        return {row.id: RowMeta(row.description, row.updated_at) for row in rows}

    async def load_route(self, route_id: str) -> RouteGroupSnapshot | None:
        row = await self._session.get(ModelRouteTable, route_id)
        return _route(row) if row is not None else None

    # --- 供应商 ---

    async def update_provider(
        self, provider_id: str, changes: Mapping[str, Any]
    ) -> ProviderSnapshot | None:
        row = await self._provider_row(provider_id)
        return await self._mutate(row, changes, _provider, _PROVIDERS)

    async def set_provider_status(
        self, provider_id: str, status: ResourceStatus
    ) -> ProviderSnapshot | None:
        row = await self._provider_row(provider_id)
        return await self._mutate(row, {"status": status.value}, _provider, _PROVIDERS)

    async def delete_provider(self, provider_id: str) -> bool:
        """凭据、节点由外键 CASCADE 一并删除；名下有模型时由调用方先拦下（外键是 RESTRICT）。"""
        return await self._remove(await self._session.get(ProviderTable, provider_id), _PROVIDERS)

    # --- 凭据 ---

    async def _credential_row(self, credential_id: str) -> ProviderCredentialTable | None:
        return await self._session.get(ProviderCredentialTable, credential_id)

    async def update_credential(
        self, credential_id: str, changes: Mapping[str, Any]
    ) -> CredentialSnapshot | None:
        row = await self._credential_row(credential_id)
        return await self._mutate(row, changes, _credential, _PROVIDERS)

    async def set_credential_status(
        self, credential_id: str, status: CredentialStatus, *, reset_failures: bool
    ) -> CredentialSnapshot | None:
        values: dict[str, Any] = {"status": status.value}
        if reset_failures:
            values.update(consecutive_failures=0, cooldown_until=None)
        row = await self._credential_row(credential_id)
        return await self._mutate(row, values, _credential, _PROVIDERS)

    async def reset_credential_status(self, credential_id: str) -> CredentialSnapshot | None:
        row = await self._credential_row(credential_id)
        return await self._mutate(row, _RESET_CREDENTIAL, _credential, _PROVIDERS)

    async def replace_credential_secret(
        self, credential_id: str, *, secret_enc: str, secret_prefix: str
    ) -> CredentialSnapshot | None:
        values = {
            **_RESET_CREDENTIAL,
            "secret_enc": secret_enc,
            "secret_prefix": secret_prefix,
            "last_error": None,
        }
        row = await self._credential_row(credential_id)
        return await self._mutate(row, values, _credential, _PROVIDERS)

    async def delete_credential(self, credential_id: str) -> bool:
        return await self._remove(await self._credential_row(credential_id), _PROVIDERS)

    # --- 节点 ---

    async def _endpoint_row(self, endpoint_id: str) -> ProviderEndpointTable | None:
        return await self._session.get(ProviderEndpointTable, endpoint_id)

    async def update_endpoint(
        self, endpoint_id: str, changes: Mapping[str, Any]
    ) -> EndpointSnapshot | None:
        row = await self._endpoint_row(endpoint_id)
        return await self._mutate(row, changes, _endpoint, _PROVIDERS)

    async def set_endpoint_status(
        self, endpoint_id: str, status: ResourceStatus
    ) -> EndpointSnapshot | None:
        row = await self._endpoint_row(endpoint_id)
        return await self._mutate(row, {"status": status.value}, _endpoint, _PROVIDERS)

    async def record_endpoint_check(
        self, endpoint_id: str, health: EndpointHealth, status: ResourceStatus
    ) -> EndpointSnapshot | None:
        error = health.last_error[:_ERROR_MAX_CHARS] if health.last_error else None
        values = {
            "status": status.value,
            "last_latency_ms": health.last_latency_ms,
            "last_checked_at": health.last_checked_at,
            "last_error": error,
        }
        row = await self._endpoint_row(endpoint_id)
        return await self._mutate(row, values, _endpoint, _PROVIDERS)

    async def delete_endpoint(self, endpoint_id: str) -> bool:
        return await self._remove(await self._endpoint_row(endpoint_id), _PROVIDERS)

    # --- 模型 ---

    async def update_model(self, model_id: str, changes: Mapping[str, Any]) -> ModelSnapshot | None:
        row = await self._session.get(ModelTable, model_id)
        return await self._mutate(row, changes, _model, _MODELS)

    async def set_model_status(self, model_id: str, status: ResourceStatus) -> ModelSnapshot | None:
        row = await self._session.get(ModelTable, model_id)
        return await self._mutate(row, {"status": status.value}, _model, _MODELS)

    async def delete_model(self, model_id: str) -> bool:
        return await self._remove(await self._session.get(ModelTable, model_id), _MODELS)

    # --- 路由 ---

    async def update_route(
        self, route_id: str, changes: Mapping[str, Any]
    ) -> RouteGroupSnapshot | None:
        row = await self._session.get(ModelRouteTable, route_id)
        return await self._mutate(row, changes, _route, _ROUTES)

    async def set_route_status(
        self, route_id: str, status: ResourceStatus
    ) -> RouteGroupSnapshot | None:
        row = await self._session.get(ModelRouteTable, route_id)
        return await self._mutate(row, {"status": status.value}, _route, _ROUTES)

    async def delete_route(self, route_id: str) -> bool:
        return await self._remove(await self._session.get(ModelRouteTable, route_id), _ROUTES)

    # --- 内部引用：路由（主、经济、备用）、向量空间、升级关系 ---

    async def find_internal_references(self, query: ReferenceQuery) -> list[ExternalReference]:
        """只有模型会被模型中心内部引用；路由别名、向量空间只被知识库与配置引用。"""
        ids = _unique(query.model_ids)
        if not ids:
            return []
        route = ModelRouteTable
        routes = await self._rows(
            select(route)
            .where(
                or_(
                    route.primary_model_id.in_(ids),
                    route.economy_model_id.in_(ids),
                    # JSONB 的 ?| 操作符：备用链里有任意一个
                    route.fallback_model_ids.has_any(array(ids, type_=Text)),
                )
            )
            .order_by(route.alias)
        )
        spaces = await self._rows(
            select(EmbeddingSpaceTable)
            .where(EmbeddingSpaceTable.model_id.in_(ids))
            .order_by(EmbeddingSpaceTable.id)
        )
        upgrades = await self._rows(
            select(ModelTable)
            .where(
                or_(
                    ModelTable.long_context_upgrade_model_id.in_(ids),
                    ModelTable.vision_upgrade_model_id.in_(ids),
                )
            )
            .order_by(ModelTable.display_name)
        )
        wanted = frozenset(ids)
        return [
            *_route_refs(routes, wanted),
            *_space_refs(spaces),
            *_upgrade_refs(upgrades, wanted),
        ]
