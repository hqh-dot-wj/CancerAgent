"""真实 PostgreSQL：凭据复位的写库口径，并发建同名时唯一约束冲突转成 409。

先查重名在内存存储的单测里覆盖；这里让「先查」看不到已有行，直接撞上数据库唯一约束，
验证驱动抛出的 IntegrityError 确实被识别成重名，而不是 500。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from http import HTTPStatus

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.crypto import EnvelopeCipher
from app.core.errors import AppError
from app.model_hub.admin_service import ModelHubAdminService
from app.model_hub.domain import (
    AuthType,
    CredentialStatus,
    DataResidency,
    DialectKind,
    HostingType,
    ModelCategory,
    ProtocolKind,
)
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    EmbeddingSpaceSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)
from app.model_hub.gateway import ModelGateway
from app.model_hub.repo import SqlAlchemyModelHubRepository
from app.model_hub.schemas import (
    EmbeddingSpaceCreateIn,
    ModelCreateIn,
    ModelRouteCreateIn,
    ProviderCreateIn,
)
from app.model_hub.tables import ProviderCredentialTable

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

CIPHER = EnvelopeCipher(active_version=1, key_ring={1: "it-admin-constraints-secret-32b"})
PROVIDER_ID = "prv_it_reset"
DIMS = 32
FAILURES = 2


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


def _cred(cred_id: str, status: CredentialStatus) -> CredentialSnapshot:
    return CredentialSnapshot(
        id=cred_id,
        provider_id=PROVIDER_ID,
        label=cred_id,
        secret_enc="enc:v1:stub",
        secret_prefix="sk-it",
        status=status,
    )


def _provider() -> ProviderSnapshot:
    return ProviderSnapshot(
        id=PROVIDER_ID,
        preset_key="qwen",
        name="复位测试",
        hosting_type=HostingType.DOMESTIC_CLOUD,
        data_residency=DataResidency.DOMESTIC,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=None,
        rerank_protocol=None,
        dialect=DialectKind.STANDARD,
        auth_type=AuthType.BEARER,
        base_url="https://api.example.com/v1",
        credentials=(
            _cred("cred_it_live", CredentialStatus.ENABLED),
            _cred("cred_it_off", CredentialStatus.DISABLED),
        ),
    )


@pytest.fixture
def factory(pg_engine: AsyncEngine) -> Factory:
    return async_sessionmaker(bind=pg_engine, expire_on_commit=False, autoflush=False)


async def _credential_row(factory: Factory, cred_id: str) -> ProviderCredentialTable:
    async with factory() as session:
        row = await session.get(ProviderCredentialTable, cred_id)
        assert row is not None
        return row


async def test_reset_clears_failures_and_cooldown_but_keeps_disabled(factory: Factory) -> None:
    async with factory() as session:
        repo = SqlAlchemyModelHubRepository(session, session_factory=factory)
        await repo.create_provider(_provider())
        await session.commit()

    until = datetime.now(tz=UTC) + timedelta(minutes=30)
    async with factory() as session:
        repo = SqlAlchemyModelHubRepository(session, session_factory=factory)
        for _ in range(FAILURES):
            await repo.mark_credential_cooldown(
                "cred_it_live",
                status=CredentialStatus.EXHAUSTED,
                cooldown_until=until,
                error_message="额度用尽",
            )
        failed = await _credential_row(factory, "cred_it_live")
        assert (failed.status, failed.consecutive_failures) == ("exhausted", FAILURES)

        for cred_id in ("cred_it_live", "cred_it_off"):
            await repo.reset_credential_status(cred_id)

    reset = await _credential_row(factory, "cred_it_live")
    assert (reset.status, reset.consecutive_failures, reset.cooldown_until) == ("enabled", 0, None)
    assert reset.last_error == "额度用尽"
    untouched = await _credential_row(factory, "cred_it_off")
    assert untouched.status == "disabled"


class BlindRepository(SqlAlchemyModelHubRepository):
    """先查重名时什么都查不到：模拟两个请求同时先查、都没查到。"""

    async def list_embedding_spaces(self) -> list[EmbeddingSpaceSnapshot]:
        return []

    async def get_route_by_alias(self, alias: str) -> RouteGroupSnapshot | None:
        _ = alias
        return None


def _admin(session: AsyncSession) -> ModelHubAdminService:
    repo = BlindRepository(session)
    gateway = ModelGateway(store=repo, cipher=CIPHER, host_resolver=_public_resolver)
    return ModelHubAdminService(
        store=repo, gateway=gateway, cipher=CIPHER, host_resolver=_public_resolver
    )


async def _seed(factory: Factory) -> tuple[str, str]:
    async with factory() as session:
        admin = _admin(session)
        provider = await admin.create_provider(
            ProviderCreateIn(preset_key="qwen", name="百炼", initial_api_key="sk-it-1")
        )
        emb = await admin.create_model(
            ModelCreateIn(
                provider_id=provider.id,
                category=ModelCategory.EMBEDDING,
                model_name="text-embedding-v4",
                display_name="向量",
            )
        )
        llm = await admin.create_model(
            ModelCreateIn(
                provider_id=provider.id,
                category=ModelCategory.LLM,
                model_name="qwen-plus",
                display_name="千问",
            )
        )
        await admin.create_embedding_space(
            EmbeddingSpaceCreateIn(name="kb-dup", model_id=emb.id, dims=DIMS)
        )
        await admin.create_route(
            ModelRouteCreateIn(alias="@dup", category=ModelCategory.LLM, primary_model_id=llm.id)
        )
        await session.commit()
    return emb.id, llm.id


async def test_unique_violations_become_409(factory: Factory) -> None:
    emb_id, llm_id = await _seed(factory)

    async with factory() as session:
        with pytest.raises(AppError) as space_err:
            await _admin(session).create_embedding_space(
                EmbeddingSpaceCreateIn(name="kb-dup", model_id=emb_id, dims=DIMS)
            )
        await session.rollback()
    assert (space_err.value.status_code, space_err.value.code) == (
        HTTPStatus.CONFLICT,
        "MODEL_SPACE_NAME_CONFLICT",
    )

    async with factory() as session:
        with pytest.raises(AppError) as route_err:
            await _admin(session).create_route(
                ModelRouteCreateIn(
                    alias="@dup", category=ModelCategory.LLM, primary_model_id=llm_id
                )
            )
        await session.rollback()
    assert (route_err.value.status_code, route_err.value.code) == (
        HTTPStatus.CONFLICT,
        "MODEL_ROUTE_ALIAS_CONFLICT",
    )
