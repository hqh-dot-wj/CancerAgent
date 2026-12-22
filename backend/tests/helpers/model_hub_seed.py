"""集成测试里造模型中心的数据：经后台服务新建供应商、模型、路由，和生产一样带默认授权。

新建时审计和默认授权都写在传入的会话里，调用方提交。改状态、收回默认授权直接写表，
只用来摆出测试要的局面。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import EnvelopeCipher
from app.iam.permissions import EVERYONE, Level, ResourceType, Subject
from app.iam.ports import GrantRecord
from app.iam.repo import SqlAlchemyIamStore
from app.model_hub.admin_service import ModelHubAdminService
from app.model_hub.domain import ModelCapability, ModelCategory, ResourceStatus
from app.model_hub.gateway import ModelGateway
from app.model_hub.repo import SqlAlchemyModelHubRepository
from app.model_hub.resources import ROUTE_ID_PREFIX
from app.model_hub.schemas import ModelCreateIn, ModelRouteCreateIn, ProviderCreateIn
from app.model_hub.tables import ModelRouteTable, ModelTable

CIPHER = EnvelopeCipher(active_version=1, key_ring={1: "it-model-hub-seed-secret-32bytes"})
SEED_ACTOR = "usr_model_admin"


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


def admin_service(session: AsyncSession, *, audited: bool = True) -> ModelHubAdminService:
    """audited=False 时没有审计会话，和内存存储的装配一样：不写审计，也不写默认授权。"""
    repo = SqlAlchemyModelHubRepository(session)
    gateway = ModelGateway(store=repo, cipher=CIPHER, host_resolver=_public_resolver)
    return ModelHubAdminService(
        store=repo,
        gateway=gateway,
        cipher=CIPHER,
        host_resolver=_public_resolver,
        audit_session=session if audited else None,
    )


async def seed_provider(session: AsyncSession, name: str = "百炼") -> str:
    provider = await admin_service(session).create_provider(
        ProviderCreateIn(preset_key="qwen", name=name), actor_id=SEED_ACTOR
    )
    return provider.id


async def seed_model(
    session: AsyncSession,
    provider_id: str,
    display_name: str,
    *,
    category: ModelCategory = ModelCategory.LLM,
    capabilities: Iterable[ModelCapability] = (),
    audited: bool = True,
) -> str:
    created = await admin_service(session, audited=audited).create_model(
        ModelCreateIn(
            provider_id=provider_id,
            category=category,
            model_name=f"name-{display_name}",
            display_name=display_name,
            capabilities=list(capabilities),
        ),
        actor_id=SEED_ACTOR,
    )
    return created.id


async def seed_route(
    session: AsyncSession,
    alias: str,
    primary_model_id: str,
    *,
    category: ModelCategory = ModelCategory.LLM,
    description: str | None = None,
) -> str:
    created = await admin_service(session).create_route(
        ModelRouteCreateIn(
            alias=alias,
            category=category,
            primary_model_id=primary_model_id,
            description=description,
        ),
        actor_id=SEED_ACTOR,
    )
    return created.id


async def disable(session: AsyncSession, resource_id: str) -> None:
    """直接改状态列：不走停用接口，免得被引用检查挡住。"""
    table = ModelRouteTable if resource_id.startswith(ROUTE_ID_PREFIX) else ModelTable
    await session.execute(
        update(table).where(table.id == resource_id).values(status=ResourceStatus.DISABLED.value)
    )


async def revoke_everyone(session: AsyncSession, resource_id: str) -> None:
    """收回新建时给全员的「使用」。"""
    await SqlAlchemyIamStore(session).delete_resource_grant(
        ResourceType.MODEL, resource_id, EVERYONE
    )


async def grant_use(session: AsyncSession, resource_id: str, subject: Subject) -> None:
    await SqlAlchemyIamStore(session).upsert_resource_grant(
        GrantRecord(
            resource_type=ResourceType.MODEL,
            resource_id=resource_id,
            subject=subject,
            level=Level.USE,
            granted_by=None,
            granted_at=datetime.now(UTC),
        )
    )
