"""管理面的公共件：操作人、依赖、审计、查找与 Out 组装（docs/design/model-hub-v2.md 第 6 节）。

ModelHubManagement 按资源拆在 provider_ops.py（供应商、凭据、节点）与 management.py（模型、路由、
向量空间）两层，公共件放这里，免得单个文件超过 500 行。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.crypto import EnvelopeCipher
from app.core.http_safety import HostResolver, IPNetwork
from app.core.logging import request_id_var
from app.model_hub.adapters import OAuth2TokenCache
from app.model_hub.admin import errors
from app.model_hub.admin import updates as upd
from app.model_hub.admin.connectivity import ConnectivityProbes, ProbeDeps
from app.model_hub.admin.health import HealthCheckOptions
from app.model_hub.admin.references import ModelReferenceRegistry, collect_references
from app.model_hub.admin_service import (
    ModelHubAdminService,
    credential_to_out,
    endpoint_to_out,
    model_to_out,
    provider_to_out,
    route_to_out,
)
from app.model_hub.credential_checks import AuthProbeOptions
from app.model_hub.domain import ResourceStatus
from app.model_hub.domain.ports import ModelHubAdminStore, ModelHubManageStore
from app.model_hub.domain.references import ExternalReference, ReferenceQuery
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    EndpointSnapshot,
    ModelSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)
from app.model_hub.gateway import ModelGateway
from app.model_hub.routing import CredentialPoolManager
from app.model_hub.schemas import CredentialOut, EndpointOut, ModelOut, ModelRouteOut, ProviderOut

__all__ = ["Actor", "ManagementBase", "ManagementDeps", "require", "status_of"]


@dataclass(frozen=True, slots=True)
class Actor:
    """写操作的操作人，进审计。"""

    actor_id: str
    client_ip: str | None = None


@dataclass(frozen=True, slots=True)
class ManagementDeps:
    """manage_store 为空时（没有数据库的装配）各方法报「未初始化」。"""

    catalog: ModelHubAdminStore
    gateway: ModelGateway
    cipher: EnvelopeCipher
    manage_store: ModelHubManageStore | None = None
    audit_session: AsyncSession | None = None
    references: ModelReferenceRegistry | None = None
    key_pool: CredentialPoolManager | None = None
    oauth_cache: OAuth2TokenCache | None = None
    allowed_cidrs: Sequence[IPNetwork] | None = None
    require_explicit_cidr: bool = False
    host_resolver: HostResolver | None = None
    # 只给测试注入假上游：节点健康检查与只验鉴权的探针
    probe_transport: httpx.AsyncBaseTransport | None = None


def status_of(enabled: bool) -> tuple[ResourceStatus, str]:
    return (ResourceStatus.ENABLED, "enable") if enabled else (ResourceStatus.DISABLED, "disable")


def require[T](found: T | None, error: Exception) -> T:
    if found is None:
        raise error
    return found


class ManagementBase:
    """各资源操作共用的依赖与工具方法。"""

    def __init__(self, deps: ManagementDeps) -> None:
        self._deps = deps
        self._policy = upd.UrlPolicy(
            deps.allowed_cidrs, deps.require_explicit_cidr, deps.host_resolver
        )
        self._health = HealthCheckOptions(
            deps.allowed_cidrs, deps.require_explicit_cidr, deps.host_resolver, deps.probe_transport
        )
        # 不带审计会话：凭据单测的审计由这里记 model_hub.credential.test
        model_probe = ModelHubAdminService(
            store=deps.catalog,
            gateway=deps.gateway,
            cipher=deps.cipher,
            allowed_cidrs=deps.allowed_cidrs,
            require_explicit_cidr=deps.require_explicit_cidr,
            host_resolver=deps.host_resolver,
            auth_probe_transport=deps.probe_transport,
        )
        auth_options = AuthProbeOptions(
            deps.allowed_cidrs, deps.require_explicit_cidr, deps.host_resolver, deps.probe_transport
        )
        self._probes = ConnectivityProbes(
            ProbeDeps(deps.catalog, deps.gateway, deps.cipher, model_probe, auth_options)
        )

    def _store(self) -> ModelHubManageStore:
        return require(self._deps.manage_store, errors.uninitialized())

    async def _audit(
        self, actor: Actor, action: str, *, resource: tuple[str, str], summary: dict[str, Any]
    ) -> None:
        if self._deps.audit_session is None:
            return
        resource_type, resource_id = resource
        await record_audit(
            self._deps.audit_session,
            actor_id=actor.actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            summary=summary,
            ip=actor.client_ip,
            request_id=request_id_var.get() or None,
        )

    async def _references(self, query: ReferenceQuery) -> list[ExternalReference]:
        return await collect_references(
            self._store(), query, registry=self._deps.references, session=self._deps.audit_session
        )

    async def _clear_key_state(self, credential_id: str) -> None:
        """启用、换 Key、删除之后清掉这把凭据在 Key 池里的冷却。"""
        if self._deps.key_pool is not None:
            await self._deps.key_pool.clear_state_async(credential_id)

    async def _provider(self, provider_id: str) -> ProviderSnapshot:
        found = await self._deps.catalog.get_provider(provider_id)
        return require(found, errors.provider_not_found(provider_id))

    async def _credential(
        self, provider_id: str, credential_id: str
    ) -> tuple[ProviderSnapshot, CredentialSnapshot]:
        provider = await self._provider(provider_id)
        found = next((c for c in provider.credentials if c.id == credential_id), None)
        return provider, require(found, errors.credential_not_found(credential_id))

    async def _endpoint(
        self, provider_id: str, endpoint_id: str
    ) -> tuple[ProviderSnapshot, EndpointSnapshot]:
        provider = await self._provider(provider_id)
        found = next((e for e in provider.endpoints if e.id == endpoint_id), None)
        return provider, require(found, errors.endpoint_not_found(endpoint_id))

    async def _model(self, model_id: str) -> ModelSnapshot:
        found = await self._deps.catalog.get_model(model_id)
        return require(found, errors.model_not_found(model_id))

    async def _route(self, route_id: str) -> RouteGroupSnapshot:
        found = await self._store().load_route(route_id)
        return require(found, errors.route_not_found(route_id))

    async def _provider_out(self, snap: ProviderSnapshot) -> ProviderOut:
        store = self._store()
        creds = await store.load_credential_health([c.id for c in snap.credentials])
        eps = await store.load_endpoint_health([e.id for e in snap.endpoints])
        return provider_to_out(
            snap, self._deps.cipher, credential_health=creds, endpoint_health=eps
        )

    async def _credential_out(self, snap: CredentialSnapshot) -> CredentialOut:
        health = await self._store().load_credential_health([snap.id])
        return credential_to_out(snap, health.get(snap.id))

    async def _endpoint_out(self, snap: EndpointSnapshot) -> EndpointOut:
        health = await self._store().load_endpoint_health([snap.id])
        return endpoint_to_out(snap, health.get(snap.id))

    async def _model_out(self, snap: ModelSnapshot) -> ModelOut:
        provider = await self._deps.catalog.get_provider(snap.provider_id)
        meta = await self._store().load_model_meta([snap.id])
        name = provider.name if provider is not None else snap.provider_id
        return model_to_out(snap, provider_name=name, meta=meta.get(snap.id))

    async def _route_out(self, snap: RouteGroupSnapshot) -> ModelRouteOut:
        meta = await self._store().load_route_meta([snap.id])
        return route_to_out(snap, meta.get(snap.id))
