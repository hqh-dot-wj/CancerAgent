"""装配管理面与用量查询两个子门面（docs/design/model-hub-v2.md 第 8.1 节）。

service.py 接近 500 行，装配放在这里；ModelHubService 只持有两个子门面。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import EnvelopeCipher
from app.core.http_safety import HostResolver, IPNetwork
from app.model_hub.adapters import OAuth2TokenCache
from app.model_hub.admin.management import ManagementDeps, ModelHubManagement
from app.model_hub.admin.references import ModelReferenceRegistry
from app.model_hub.admin.usage import ModelHubUsage, UsageDeps
from app.model_hub.domain.ports import ModelHubAdminStore, ModelHubManageStore, UsageQueryStore
from app.model_hub.gateway import ModelGateway
from app.model_hub.routing import CredentialPoolManager

__all__ = ["CoreDeps", "ManagementWiring", "build_subfacades"]


@dataclass(frozen=True, slots=True)
class ManagementWiring:
    """v2 管理面与用量查询要的额外依赖；不传时子门面照样构造，调用时报「未初始化」。"""

    manage_store: ModelHubManageStore | None = None
    usage_store: UsageQueryStore | None = None
    references: ModelReferenceRegistry | None = None
    key_pool: CredentialPoolManager | None = None
    oauth_cache: OAuth2TokenCache | None = None


@dataclass(frozen=True, slots=True)
class CoreDeps:
    """ModelHubService 自己已有、子门面也要用的依赖。"""

    catalog: ModelHubAdminStore
    gateway: ModelGateway
    cipher: EnvelopeCipher
    audit_session: AsyncSession | None = None
    allowed_cidrs: Sequence[IPNetwork] | None = None
    require_explicit_cidr: bool = False
    host_resolver: HostResolver | None = None


def build_subfacades(
    core: CoreDeps, wiring: ManagementWiring | None
) -> tuple[ModelHubManagement, ModelHubUsage]:
    extra = wiring or ManagementWiring()
    management = ModelHubManagement(
        ManagementDeps(
            catalog=core.catalog,
            gateway=core.gateway,
            cipher=core.cipher,
            manage_store=extra.manage_store,
            audit_session=core.audit_session,
            references=extra.references,
            key_pool=extra.key_pool,
            oauth_cache=extra.oauth_cache,
            allowed_cidrs=core.allowed_cidrs,
            require_explicit_cidr=core.require_explicit_cidr,
            host_resolver=core.host_resolver,
        )
    )
    usage = ModelHubUsage(
        UsageDeps(
            catalog=core.catalog,
            usage_store=extra.usage_store,
            references=extra.references,
            session=core.audit_session,
        )
    )
    return management, usage
