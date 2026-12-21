"""同一个门面并发调模型（真实 PostgreSQL，docs/design/knowledge-v1.md 第 8.2 节、第二轮验收 1）。

门面由 build_db_model_hub_service 绑在一个会话上，不带目录缓存，每次调用都经仓储读库；
没配会话工厂，计量也写在这个会话上。仓储自己串行用会话，所以并发调用不报会话并发错误；
锁只罩住读库那一段，HTTP 调用在时间上重叠。上游用假的 HTTP 传输，记录同时在途的请求数。
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
from collections.abc import AsyncIterator, Awaitable
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.crypto import EnvelopeCipher
from app.core.http_client import HttpClientPool, MTLSConfig
from app.model_hub.domain import (
    EmbedInputKind,
    EmbedRequest,
    ModelCategory,
    RerankRequest,
)
from app.model_hub.repo import SqlAlchemyModelHubRepository
from app.model_hub.schemas import EmbeddingSpaceCreateIn, ModelCreateIn, ProviderCreateIn
from app.model_hub.service import ModelHubService, build_db_model_hub_service

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

DIMS = 32
EMBED_CALLS = 3
RERANK_CALLS = 2
READ_ROUNDS = 5
RERANK_MODEL_NAME = "bge-reranker"
DOCUMENTS = ("甲", "乙")
# 每个请求最多等这么久让其余请求到齐；串行时会等满再返回，峰值只有 1，断言失败而不是卡住
ARRIVAL_TIMEOUT_SECONDS = 3.0
TEST_TIMEOUT_SECONDS = 30.0
UPSTREAM_HOST = "10.20.0.5"
BASE_URL = f"http://{UPSTREAM_HOST}:8000/v1"
SELF_HOSTED_CIDR = ipaddress.ip_network("10.0.0.0/8")


class OverlapTransport(httpx.AsyncBaseTransport):
    """记录同时在途的请求数；每个请求等到 expected 个请求都在途（或超时）才回包。"""

    def __init__(self, expected: int) -> None:
        self._expected = expected
        self._all_in = asyncio.Event()
        self.in_flight = 0
        self.peak = 0
        self.paths: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        self.paths.append(request.url.path)
        if self.in_flight >= self._expected:
            self._all_in.set()
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._all_in.wait(), ARRIVAL_TIMEOUT_SECONDS)
            return _reply(request)
        finally:
            self.in_flight -= 1


def _reply(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    if request.url.path.endswith("/embeddings"):
        data = [{"index": i, "embedding": [0.125] * DIMS} for i, _ in enumerate(body["input"])]
        return httpx.Response(200, json={"data": data, "usage": {"prompt_tokens": 4}})
    results = [{"index": i, "relevance_score": 0.5} for i, _ in enumerate(body["documents"])]
    return httpx.Response(200, json={"results": results})


class FixedClientPool(HttpClientPool):
    """所有上游都走同一个装了假传输的客户端（门面只接受连接池，不接受传输）。"""

    def __init__(self, client: httpx.AsyncClient) -> None:
        super().__init__()
        self._fixed = client

    def get_client(
        self,
        *,
        proxy_url: str | None = None,
        mtls: MTLSConfig | None = None,
        allow_private: bool = False,
    ) -> httpx.AsyncClient:
        return self._fixed


def _service(session: AsyncSession, pool: HttpClientPool) -> ModelHubService:
    return build_db_model_hub_service(
        db_session=session,
        cipher=EnvelopeCipher(active_version=1, key_ring={1: "it-concurrency-master-secret-32b"}),
        http_client_pool=pool,
        allowed_cidrs=[SELF_HOSTED_CIDR],
    )


@dataclass(frozen=True)
class Catalog:
    space_id: int
    provider_id: str
    rerank_id: str


@pytest.fixture
async def fresh_connection_factory(pg_engine: AsyncEngine, pg_url: str) -> AsyncIterator[Factory]:
    """每次取连接都新建（NullPool）：会话第一次用库要等连接建好，并发进来的调用会撞上
    SQLAlchemy 的并发保护（isce）。连接池里有现成连接时，同一连接上的并发执行由 psycopg
    自己排队，重叠使用不一定报错。pg_engine 负责建表。"""
    _ = pg_engine
    engine = create_async_engine(pg_url, poolclass=NullPool)
    try:
        yield async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    finally:
        await engine.dispose()


async def _seed_catalog(svc: ModelHubService) -> Catalog:
    """自建 vLLM：一个向量模型（建好空间）和一个重排模型。"""
    provider = await svc.create_provider(
        ProviderCreateIn(
            preset_key="vllm",
            name="自建推理",
            base_url=BASE_URL,
            rerank_url=f"{BASE_URL}/rerank",
            initial_api_key=SecretStr("sk-it-concurrency"),
        )
    )
    embed_model = await svc.create_model(
        ModelCreateIn(
            provider_id=provider.id,
            category=ModelCategory.EMBEDDING,
            model_name="bge-m3",
            display_name="向量",
            default_params={"dims": DIMS},
        )
    )
    rerank_model = await svc.create_model(
        ModelCreateIn(
            provider_id=provider.id,
            category=ModelCategory.RERANK,
            model_name=RERANK_MODEL_NAME,
            display_name="重排",
        )
    )
    space = await svc.create_embedding_space(
        EmbeddingSpaceCreateIn(name="it-space", model_id=embed_model.id, dims=DIMS)
    )
    return Catalog(space_id=space.id, provider_id=provider.id, rerank_id=rerank_model.id)


async def _seeded(factory: Factory) -> Catalog:
    async with factory() as session:
        catalog = await _seed_catalog(_service(session, HttpClientPool()))
        await session.commit()
    return catalog


def _calls(svc: ModelHubService, catalog: Catalog) -> list[Awaitable[Any]]:
    embeds = [
        svc.embed(
            EmbedRequest(
                space_id=catalog.space_id, texts=(f"问题{i}",), input_kind=EmbedInputKind.QUERY
            )
        )
        for i in range(EMBED_CALLS)
    ]
    reranks = [
        svc.rerank(
            RerankRequest(model_or_route=catalog.rerank_id, query="年假", documents=DOCUMENTS)
        )
        for _ in range(RERANK_CALLS)
    ]
    return [*embeds, *reranks]


def _catalog_reads(repo: SqlAlchemyModelHubRepository, catalog: Catalog) -> list[Awaitable[Any]]:
    return [
        repo.get_embedding_space(catalog.space_id),
        repo.get_model(catalog.rerank_id),
        repo.get_provider(catalog.provider_id),
        repo.get_models_by_ids([catalog.rerank_id]),
        repo.get_providers_by_ids([catalog.provider_id]),
        repo.list_models_by_name(RERANK_MODEL_NAME, ModelCategory.RERANK),
        repo.get_route_by_alias("@missing"),
        repo.list_providers(),
    ]


async def test_concurrent_embed_and_rerank_overlap_on_one_session(
    fresh_connection_factory: Factory,
) -> None:
    catalog = await _seeded(fresh_connection_factory)
    transport = OverlapTransport(expected=EMBED_CALLS + RERANK_CALLS)
    async with (
        httpx.AsyncClient(transport=transport) as client,
        fresh_connection_factory() as session,
    ):
        # 新会话还没连接：并发进来的第一批读库都要等连接建好
        svc = _service(session, FixedClientPool(client))
        async with asyncio.timeout(TEST_TIMEOUT_SECONDS):
            responses = await asyncio.gather(*_calls(svc, catalog))
        await session.rollback()

    embedded, reranked = responses[:EMBED_CALLS], responses[EMBED_CALLS:]
    assert all(len(item.vectors) == 1 and len(item.vectors[0]) == DIMS for item in embedded)
    assert all(len(item.items) == len(DOCUMENTS) for item in reranked)
    assert sorted(transport.paths) == sorted(
        ["/v1/embeddings"] * EMBED_CALLS + ["/v1/rerank"] * RERANK_CALLS
    )
    assert transport.peak == EMBED_CALLS + RERANK_CALLS  # 全部 HTTP 调用同时在途


async def test_concurrent_repository_reads_on_one_pg_session(
    fresh_connection_factory: Factory,
) -> None:
    """不经网关：真实会话上并发读目录，每一轮的结果都和逐个读一致，不报会话并发错误。"""
    catalog = await _seeded(fresh_connection_factory)
    async with fresh_connection_factory() as session:
        repo = SqlAlchemyModelHubRepository(session)
        expected = [await call for call in _catalog_reads(repo, catalog)]

    async with fresh_connection_factory() as session:
        repo = SqlAlchemyModelHubRepository(session)
        reads = [call for _ in range(READ_ROUNDS) for call in _catalog_reads(repo, catalog)]
        async with asyncio.timeout(TEST_TIMEOUT_SECONDS):
            results = await asyncio.gather(*reads)

    per_round = len(expected)
    rounds = [results[start : start + per_round] for start in range(0, len(results), per_round)]
    assert len(rounds) == READ_ROUNDS
    assert all(item == expected for item in rounds)
    space, model, provider = expected[:3]
    assert space is not None and space.id == catalog.space_id
    assert model is not None and model.id == catalog.rerank_id
    assert provider is not None and len(provider.credentials) == 1
