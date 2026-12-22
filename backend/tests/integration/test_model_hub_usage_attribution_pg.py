"""真实 PostgreSQL：流水带归属与请求目标，失败行走独立事务，查询向量缓存的命中计量。

对应 docs/design/model-hub-v2.md 第 10 节验收 2、3、4。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.cache import CacheClient
from app.core.crypto import EnvelopeCipher
from app.core.errors import AppError
from app.core.utils.json_util import loads
from app.model_hub.domain import (
    AttributionContext,
    AuthType,
    CanonicalMessage,
    ChatRequest,
    DataResidency,
    DialectKind,
    EmbedInputKind,
    EmbedRequest,
    HostingType,
    ModelCategory,
    ModelTier,
    ModelUpstreamUnavailableError,
    ProtocolKind,
    UsagePurpose,
)
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    ModelSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)
from app.model_hub.gateway import ModelGateway
from app.model_hub.repo import SqlAlchemyModelHubRepository
from app.model_hub.service import ModelHubService
from app.model_hub.tables import ModelUsageLogTable
from tests.conftest import FakeAsyncRedis

pytestmark = pytest.mark.integration

CIPHER = EnvelopeCipher(active_version=1, key_ring={1: "usage-attribution-master-key-32bytes"})
PROVIDER_ID = "prv_ua"
PRIMARY = "mdl_ua_primary"
BACKUP = "mdl_ua_backup"
EMBED = "mdl_ua_embed"
ROUTE = "@ua-chat"
DIMS = 4
KB_ID = "kb-ua-1"
DOC_ID = "doc-ua-1"
EMBED_TOKENS = 5
UNAVAILABLE = 503


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


def _provider() -> ProviderSnapshot:
    cred = CredentialSnapshot(
        id="cred_ua",
        provider_id=PROVIDER_ID,
        label="primary",
        secret_enc=CIPHER.encrypt("sk-ua-0001", aad="provider_credential:cred_ua"),
        secret_prefix="sk-ua",
    )
    return ProviderSnapshot(
        id=PROVIDER_ID,
        preset_key="qwen",
        name="百炼",
        hosting_type=HostingType.DOMESTIC_CLOUD,
        data_residency=DataResidency.DOMESTIC,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=ProtocolKind.OPENAI_COMPAT,
        rerank_protocol=None,
        dialect=DialectKind.STANDARD,
        auth_type=AuthType.BEARER,
        base_url="https://api.example.com/v1",
        credentials=(cred,),
    )


def _model(model_id: str, category: ModelCategory = ModelCategory.LLM) -> ModelSnapshot:
    return ModelSnapshot(
        id=model_id,
        provider_id=PROVIDER_ID,
        category=category,
        model_name=f"{model_id}-name",
        display_name=model_id,
        tier=ModelTier.BALANCED,
    )


@dataclass
class Upstream:
    failing: set[str] = field(default_factory=set)
    embed_calls: int = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = loads(request.content)
        if body["model"] in self.failing:
            return httpx.Response(UNAVAILABLE, json={"error": {"message": "busy"}})
        if request.url.path.endswith("/embeddings"):
            self.embed_calls += 1
            data = [{"index": i, "embedding": [0.5] * DIMS} for i, _ in enumerate(body["input"])]
            usage = {"prompt_tokens": EMBED_TOKENS}
            return httpx.Response(200, json={"data": data, "usage": usage})
        choice = {"message": {"content": "pong"}, "finish_reason": "stop"}
        usage = {"prompt_tokens": 6, "completion_tokens": 3}
        return httpx.Response(200, json={"choices": [choice], "usage": usage})


@dataclass
class Env:
    factory: async_sessionmaker[AsyncSession]
    space_id: int
    upstream: Upstream
    cache: CacheClient = field(default_factory=lambda: CacheClient(FakeAsyncRedis()))

    def service(self, session: AsyncSession) -> ModelHubService:
        repo = SqlAlchemyModelHubRepository(session, session_factory=self.factory)
        gateway = ModelGateway(
            store=repo,
            cipher=CIPHER,
            cache=self.cache,
            host_resolver=_public_resolver,
            transport_override=httpx.MockTransport(self.upstream),
        )
        return ModelHubService(store=repo, gateway=gateway, cipher=CIPHER)

    async def rows(self) -> list[ModelUsageLogTable]:
        async with self.factory() as session:
            stmt = select(ModelUsageLogTable).order_by(ModelUsageLogTable.id)
            return list((await session.execute(stmt)).scalars())


async def _env(pg_engine: AsyncEngine, *failing: str) -> Env:
    factory = async_sessionmaker(bind=pg_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        repo = SqlAlchemyModelHubRepository(session, session_factory=factory)
        await repo.create_provider(_provider())
        for model in (_model(PRIMARY), _model(BACKUP), _model(EMBED, ModelCategory.EMBEDDING)):
            await repo.create_model(model)
        await repo.create_route(
            RouteGroupSnapshot(
                id="rt_ua",
                alias=ROUTE,
                category=ModelCategory.LLM,
                primary_model_id=PRIMARY,
                fallback_model_ids=(BACKUP,),
            )
        )
        space = await repo.create_embedding_space(
            name="ua",
            model_id=EMBED,
            model_version="v1",
            dims=DIMS,
            input_format="passage_query",
            vector_type="vector",
        )
        await session.commit()
    return Env(factory, space.id, Upstream(failing={f"{m}-name" for m in failing}))


def _attr(purpose: UsagePurpose, *, document: bool = True) -> AttributionContext:
    return AttributionContext(
        user_id="u1", kb_id=KB_ID, document_id=DOC_ID if document else None, purpose=purpose
    )


def _chat(target: str) -> ChatRequest:
    return ChatRequest(
        model_or_route=target,
        messages=(CanonicalMessage.user("描述这张图"),),
        attribution=_attr(UsagePurpose.FIGURE_DESCRIBE),
    )


async def test_rows_carry_attribution_and_requested_target(pg_engine: AsyncEngine) -> None:
    env = await _env(pg_engine, PRIMARY)
    async with env.factory() as session:
        svc = env.service(session)
        await svc.chat(_chat(ROUTE))
        await svc.embed(
            EmbedRequest(
                space_id=env.space_id, texts=("段落",), attribution=_attr(UsagePurpose.INGEST_EMBED)
            )
        )
        await session.commit()

    chat_row, embed_row = await env.rows()
    # 主模型失败、备用成功：只有一行成功，请求目标是别名而不是解析后的模型
    assert (chat_row.status, chat_row.model_id, chat_row.transition) == ("ok", BACKUP, "degraded")
    assert (chat_row.requested_target, chat_row.purpose) == (ROUTE, "figure_describe")
    assert (chat_row.kb_id, chat_row.document_id) == (KB_ID, DOC_ID)
    assert (embed_row.requested_target, embed_row.purpose) == (
        f"space:{env.space_id}",
        "ingest_embed",
    )
    assert (embed_row.kb_id, embed_row.document_id, embed_row.input_tokens) == (
        KB_ID,
        DOC_ID,
        EMBED_TOKENS,
    )


async def test_failure_rows_survive_request_rollback(pg_engine: AsyncEngine) -> None:
    env = await _env(pg_engine, PRIMARY, BACKUP)
    async with env.factory() as session:
        svc = env.service(session)
        with pytest.raises(ModelUpstreamUnavailableError):
            await svc.chat(_chat(ROUTE))
        with pytest.raises(AppError) as missing:
            await svc.chat(_chat("@ua-missing"))
        await session.rollback()

    exhausted, not_found = await env.rows()
    assert (exhausted.status, exhausted.error_code, exhausted.transition) == (
        "error",
        "MODEL_UPSTREAM_UNAVAILABLE",
        "failed",
    )
    assert (exhausted.provider_id, exhausted.model_id, exhausted.credential_id) == (
        PROVIDER_ID,
        BACKUP,
        "cred_ua",
    )
    assert (exhausted.requested_target, exhausted.kb_id, exhausted.purpose) == (
        ROUTE,
        KB_ID,
        "figure_describe",
    )
    assert (exhausted.input_tokens, exhausted.output_tokens, exhausted.cost_cny) == (0, 0, 0.0)
    assert (not_found.provider_id, not_found.model_id) == (None, None)
    assert (not_found.error_code, not_found.requested_target) == (
        missing.value.code,
        "@ua-missing",
    )


async def test_query_cache_full_hits_skip_row_partial_hits_counted(pg_engine: AsyncEngine) -> None:
    env = await _env(pg_engine)

    def _query(*texts: str) -> EmbedRequest:
        return EmbedRequest(
            space_id=env.space_id,
            texts=texts,
            input_kind=EmbedInputKind.QUERY,
            attribution=_attr(UsagePurpose.HIT_TEST, document=False),
        )

    async with env.factory() as session:
        svc = env.service(session)
        await svc.embed(_query("退货政策"))
        partial = await svc.embed(_query("退货政策", "运费"))
        full = await svc.embed(_query("退货政策", "运费"))

    assert (partial.cache_hits, full.cache_hits) == (1, 2)
    assert env.upstream.embed_calls == 2
    first, second = await env.rows()
    assert first.usage_metrics == {}
    assert second.usage_metrics == {"cache_hits": 1.0}
    assert (second.purpose, second.kb_id, second.document_id) == ("hit_test", KB_ID, None)
