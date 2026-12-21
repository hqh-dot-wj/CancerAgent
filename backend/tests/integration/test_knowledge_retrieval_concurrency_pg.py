"""检索里的模型调用并发（docs/design/knowledge-v1.md 第 8.2 节第 2 步、第二轮验收 1）。

检索服务不再给模型中心调用加锁：一次检索里各空间的查询向量并发取；
评测用 isolated() 另开的多个检索服务共用一个模型中心，各自的 embed、rerank 也并发。
替身模型中心让 embed（或 rerank）等到 expected 个调用都在途才返回，记录同时在途的峰值；
串行时每个调用等满超时才返回，峰值只有 1，断言失败而不是卡住。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.knowledge.retrieval import RetrievalRequest, RetrievalService
from app.model_hub.domain import EmbedRequest, EmbedResponse, RerankRequest, RerankResponse
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.knowledge_retrieval_corpus import DIMS, MANUAL, seed_corpus

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

PAIR = 2
SECOND_SPACE = 2
BACKUP_INDEX = 2
ARRIVAL_TIMEOUT_SECONDS = 3.0
TEST_TIMEOUT_SECONDS = 30.0
RERANK_ROUTE = "@rerank"
BACKUP = MANUAL[BACKUP_INDEX]


@dataclass
class Rendezvous:
    """进来的调用都等到 expected 个同时在途（或超时）才放行，记录在途峰值。"""

    expected: int
    in_flight: int = 0
    peak: int = 0
    _all_in: asyncio.Event = field(default_factory=asyncio.Event)

    @contextlib.asynccontextmanager
    async def enter(self) -> AsyncIterator[None]:
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        if self.in_flight >= self.expected:
            self._all_in.set()
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._all_in.wait(), ARRIVAL_TIMEOUT_SECONDS)
            yield
        finally:
            self.in_flight -= 1


@dataclass
class RendezvousHub(FakeModelHub):
    embeds: Rendezvous = field(default_factory=lambda: Rendezvous(expected=PAIR))
    reranks: Rendezvous = field(default_factory=lambda: Rendezvous(expected=PAIR))

    async def embed(self, request: EmbedRequest) -> EmbedResponse:
        async with self.embeds.enter():
            return await super().embed(request)

    async def rerank(self, request: RerankRequest) -> RerankResponse:
        async with self.reranks.enter():
            return await super().rerank(request)


def _hub(*space_ids: int) -> RendezvousHub:
    hub = RendezvousHub()
    for space_id in space_ids:
        hub.add_space(space_id, dims=DIMS, model_id=f"embed-{space_id}")
    return hub


@contextlib.contextmanager
def _sql_while_embedding(engine: AsyncEngine, hub: RendezvousHub) -> Iterator[list[str]]:
    """记下 embed 在途时发出的 SQL：检索在并发取查询向量期间不该碰会话。"""
    seen: list[str] = []

    def _before(
        _conn: object,
        _cursor: object,
        statement: str,
        _params: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if hub.embeds.in_flight:
            seen.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _before)
    try:
        yield seen
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _before)


async def test_query_vectors_for_each_space_are_fetched_concurrently(
    pg_engine: AsyncEngine, pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = _hub(1, SECOND_SPACE)
    first = await seed_corpus(pg_session_factory, hub, name="手册一")
    second = await seed_corpus(pg_session_factory, hub, name="手册二", space_id=SECOND_SPACE)
    request = RetrievalRequest(kb_ids=(first.kb_id, second.kb_id), query=BACKUP)

    with _sql_while_embedding(pg_engine, hub) as sql_during_embed:
        async with pg_session_factory() as session:
            service = RetrievalService(session, hub, test_settings)
            async with asyncio.timeout(TEST_TIMEOUT_SECONDS):
                result = await service.retrieve(request)

    assert hub.embeds.peak == PAIR  # 两个空间的 embed 同时在途
    assert sorted(call.space_id for call in hub.embed_calls) == [1, SECOND_SPACE]
    vector_routes = [route for route in result.trace.routes if route.space_id is not None]
    assert sorted((route.space_id, route.error) for route in vector_routes) == [
        (1, None),
        (SECOND_SPACE, None),
    ]
    assert {paragraph.kb_id for paragraph in result.paragraphs} == {first.kb_id, second.kb_id}
    assert sql_during_embed == []


async def test_isolated_services_call_the_shared_hub_concurrently(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """评测的用法：每条用例一个 isolated() 服务，共用同一个模型中心，embed、rerank 都不排队。"""
    hub = _hub(1)
    doc = await seed_corpus(pg_session_factory, hub)
    settings = test_settings.model_copy(update={"knowledge_rerank_default_route": RERANK_ROUTE})
    request = RetrievalRequest(kb_ids=(doc.kb_id,), query=BACKUP)

    async with pg_session_factory() as session:
        service = RetrievalService(session, hub, settings)
        assert service.can_isolate
        async with service.isolated() as left, service.isolated() as right:
            async with asyncio.timeout(TEST_TIMEOUT_SECONDS):
                results = await asyncio.gather(left.retrieve(request), right.retrieve(request))

    assert (hub.embeds.peak, hub.reranks.peak) == (PAIR, PAIR)
    assert len(hub.rerank_calls) == PAIR
    expected_top = doc.paragraph_ids[BACKUP_INDEX]
    assert [result.paragraphs[0].paragraph_id for result in results] == [expected_top] * PAIR
    assert all(result.trace.rerank is not None for result in results)
