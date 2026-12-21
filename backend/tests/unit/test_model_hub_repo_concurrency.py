"""模型中心仓储串行用会话（docs/design/knowledge-v1.md 第 8.2 节）：并发调用不会重叠使用同一个会话。

假会话在 get、execute、flush 里多次让出控制权；进入时已有调用在用就抛错。
所以并发 gather 不报错，就说明仓储确实把用会话的那一段串行了。
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.model_hub.domain import (
    AuthType,
    CredentialStatus,
    DataResidency,
    DialectKind,
    HostingType,
    ModelCategory,
    ModelTier,
    ProtocolKind,
    UsageLogRecord,
)
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    EndpointSnapshot,
    ModelSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)
from app.model_hub.repo import SqlAlchemyModelHubRepository
from app.model_hub.tables import ModelTable

pytestmark = pytest.mark.unit

YIELDS_PER_CALL = 3
ROUNDS = 4
GATE_TIMEOUT_SECONDS = 2.0


class OverlapError(RuntimeError):
    """假会话被两个调用同时使用。"""


class _EmptyResult:
    def scalars(self) -> _EmptyResult:
        return self

    def all(self) -> list[Any]:
        return []

    def scalar_one_or_none(self) -> Any:
        return None


class ExclusiveSession:
    """只许一个调用同时在用；I/O 方法里让出几次控制权，好让重叠暴露出来。"""

    def __init__(self) -> None:
        self._busy = False
        self.calls: list[str] = []
        self.added: list[object] = []

    @contextmanager
    def _using(self, name: str) -> Iterator[None]:
        if self._busy:
            raise OverlapError(f"{name}：会话正被另一个调用使用")
        self._busy = True
        self.calls.append(name)
        try:
            yield
        finally:
            self._busy = False

    async def _io(self, name: str) -> None:
        with self._using(name):
            for _ in range(YIELDS_PER_CALL):
                await asyncio.sleep(0)

    async def get(self, table: object, key: object) -> None:
        await self._io("get")

    async def execute(self, stmt: object) -> _EmptyResult:
        await self._io("execute")
        return _EmptyResult()

    async def flush(self) -> None:
        await self._io("flush")

    def add(self, row: object) -> None:
        with self._using("add"):
            self.added.append(row)

    def add_all(self, rows: list[object]) -> None:
        with self._using("add_all"):
            self.added.extend(rows)


def _repo(session: ExclusiveSession) -> SqlAlchemyModelHubRepository:
    return SqlAlchemyModelHubRepository(cast(AsyncSession, session))


def _provider(index: int) -> ProviderSnapshot:
    pid = f"prv_c_{index}"
    return ProviderSnapshot(
        id=pid,
        preset_key="vllm",
        name=f"自建-{index}",
        hosting_type=HostingType.SELF_HOSTED,
        data_residency=DataResidency.INTERNAL,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=ProtocolKind.OPENAI_COMPAT,
        rerank_protocol=None,
        dialect=DialectKind.VLLM,
        auth_type=AuthType.BEARER,
        base_url="http://10.0.0.1:8000/v1",
        credentials=(_credential(pid, index),),
        endpoints=(_endpoint(pid, index),),
    )


def _credential(provider_id: str, index: int) -> CredentialSnapshot:
    return CredentialSnapshot(
        id=f"cred_c_{provider_id}_{index}",
        provider_id=provider_id,
        label="primary",
        secret_enc="enc:v1:stub",
        secret_prefix="sk-c",
    )


def _endpoint(provider_id: str, index: int) -> EndpointSnapshot:
    return EndpointSnapshot(
        id=f"ep_c_{provider_id}_{index}",
        provider_id=provider_id,
        name=f"n{index}",
        base_url="http://10.0.0.1:8000/v1",
    )


def _model(index: int) -> ModelSnapshot:
    return ModelSnapshot(
        id=f"mdl_c_{index}",
        provider_id="prv_c_0",
        category=ModelCategory.EMBEDDING,
        model_name="bge-m3",
        display_name=f"向量-{index}",
        tier=ModelTier.BALANCED,
    )


def _route(index: int) -> RouteGroupSnapshot:
    return RouteGroupSnapshot(
        id=f"rt_c_{index}",
        alias=f"@embed-{index}",
        category=ModelCategory.EMBEDDING,
        primary_model_id="mdl_c_0",
    )


def _usage(index: int, *, idempotent: bool) -> UsageLogRecord:
    return UsageLogRecord(
        provider_id="prv_c_0",
        model_id="mdl_c_0",
        credential_id=None,
        category="embedding",
        input_tokens=index,
        idempotency_key=f"usage-{index}" if idempotent else None,
    )


def _reads(repo: SqlAlchemyModelHubRepository) -> list[Any]:
    """网关、路由规划、文档解析作业会走到的全部读方法。"""
    return [
        repo.get_model("mdl_c_0"),
        repo.get_models_by_ids(["mdl_c_0", "mdl_c_1"]),
        repo.list_models_by_name("bge-m3", ModelCategory.EMBEDDING),
        repo.get_provider("prv_c_0"),
        repo.get_providers_by_ids(["prv_c_0", "prv_c_1"]),
        repo.get_route_by_alias("@embed-0"),
        repo.get_embedding_space(1),
    ]


def _admin_reads(repo: SqlAlchemyModelHubRepository) -> list[Any]:
    return [
        repo.list_providers(),
        repo.list_models(category="embedding"),
        repo.list_embedding_spaces(),
        repo.list_routes(),
    ]


def _writes(repo: SqlAlchemyModelHubRepository, index: int) -> list[Any]:
    return [
        repo.create_provider(_provider(index)),
        repo.add_credential(_credential("prv_c_0", index)),
        repo.add_endpoint(_endpoint("prv_c_0", index)),
        repo.create_model(_model(index)),
        repo.create_embedding_space(
            name=f"space-{index}",
            model_id="mdl_c_0",
            model_version="v1",
            dims=32,
            input_format="text",
            vector_type="vector",
        ),
        repo.create_route(_route(index)),
    ]


def _shared_session_writes(repo: SqlAlchemyModelHubRepository, index: int) -> list[Any]:
    """没配会话工厂时，计量和冷却退回调用方会话。"""
    return [
        repo.record_usage(_usage(index, idempotent=False)),
        repo.record_usage(_usage(index, idempotent=True)),
        repo.mark_credential_cooldown(
            "cred_c_0",
            status=CredentialStatus.COOLDOWN,
            cooldown_until=None,
            error_message="429",
        ),
    ]


async def test_fake_session_detects_overlapping_use() -> None:
    """先确认假会话能发现重叠：绕过仓储直接并发用它，必然报错。"""
    session = ExclusiveSession()
    with pytest.raises(OverlapError):
        await asyncio.gather(session.execute(select(ModelTable)), session.get(ModelTable, "x"))


async def test_concurrent_gateway_reads_are_serialized() -> None:
    session = ExclusiveSession()
    repo = _repo(session)
    calls = [call for _ in range(ROUNDS) for call in _reads(repo)]
    await asyncio.gather(*calls)
    # get_models_by_ids、get_providers_by_ids 各一条 SQL，其余每个读方法一次 get 或 execute
    assert len(session.calls) == len(calls)


async def test_concurrent_admin_and_shared_session_writes_are_serialized() -> None:
    session = ExclusiveSession()
    repo = _repo(session)
    calls: list[Any] = []
    for index in range(ROUNDS):
        calls += _reads(repo) + _admin_reads(repo) + _writes(repo, index)
        calls += _shared_session_writes(repo, index)
    results = await asyncio.gather(*calls)

    assert len(results) == len(calls)
    created = [item for item in results if isinstance(item, ProviderSnapshot)]
    assert sorted(p.id for p in created) == [f"prv_c_{i}" for i in range(ROUNDS)]
    assert all(len(p.credentials) == 1 and len(p.endpoints) == 1 for p in created)


async def test_lock_is_released_between_reads() -> None:
    """锁只罩住读库那一段：两次读之间的等待（如 HTTP）里，别的调用照样能用仓储。"""
    session = ExclusiveSession()
    repo = _repo(session)
    barrier = asyncio.Barrier(ROUNDS)

    async def gateway_call() -> None:
        await repo.get_embedding_space(1)
        await repo.get_model("mdl_c_0")
        await barrier.wait()  # 相当于 HTTP 调用：所有调用都要同时走到这里
        await repo.record_usage(_usage(0, idempotent=True))

    async with asyncio.timeout(GATE_TIMEOUT_SECONDS):
        await asyncio.gather(*(gateway_call() for _ in range(ROUNDS)))
