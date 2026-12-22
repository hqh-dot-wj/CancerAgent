"""凭据冷却范围：模型级（上游 429、百度接口额度用尽）只挡（凭据，模型），凭据级挡整把凭据。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx
import pytest

from app.model_hub.domain import (
    AuthType,
    CredentialStatus,
    DataResidency,
    DialectKind,
    DocumentParseJobRequest,
    HostingType,
    ModelCategory,
    ModelCredentialError,
    ModelGatewayError,
    ModelRateLimitedError,
    ModelTier,
    ProtocolKind,
)
from app.model_hub.domain.exceptions import CooldownScope, LocalRateLimitedError
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    ModelSnapshot,
    ProviderSnapshot,
    ResolvedCandidate,
)
from app.model_hub.execution import ResilientExecutionEngine, UnaryExecutionOutcome
from app.model_hub.routing import CredentialPoolManager
from app.model_hub.schemas import ModelRouteCreateIn
from tests.conftest import FakeAsyncRedis
from tests.helpers.model_hub_doc_jobs_baidu import (
    PADDLE,
    PDF_BYTES,
    UNLIMITED,
    ScriptedBaidu,
    build_baidu_env,
    error_body,
    new_cipher,
    reply,
    submit_body,
)
from tests.unit.test_model_hub_gateway_and_admin import InMemoryModelHubStore

pytestmark = pytest.mark.unit

PROVIDER_ID = "prv_cd"
MODEL_A = "mdl_a"
MODEL_B = "mdl_b"
RETRY_AFTER = 30
LONG_COOLDOWN = 1800
CIPHER = new_cipher()


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


@dataclass
class ManualClock:
    """手动推进的单调时钟，Key 池与假 Redis 共用，过期跟着测试时间走。"""

    now: float = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class SpyStore(InMemoryModelHubStore):
    """记下每次写凭据行冷却。"""

    def __init__(self) -> None:
        super().__init__()
        self.cooldowns: list[tuple[str, CredentialStatus]] = []

    async def mark_credential_cooldown(
        self,
        credential_id: str,
        *,
        status: CredentialStatus,
        cooldown_until: datetime | None,
        error_message: str,
    ) -> None:
        self.cooldowns.append((credential_id, status))
        await super().mark_credential_cooldown(
            credential_id,
            status=status,
            cooldown_until=cooldown_until,
            error_message=error_message,
        )

    async def reset_credential_status(self, credential_id: str) -> None:
        self.cooldowns.append((credential_id, CredentialStatus.ENABLED))
        await super().reset_credential_status(credential_id)


class CountingRedis(FakeAsyncRedis):
    """数一数冷却读取走了几次往返。"""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.get_calls = 0
        self.mget_calls: list[list[str]] = []

    async def get(self, name: str) -> str | None:
        self.get_calls += 1
        return await super().get(name)

    async def mget(self, keys: Any, *args: str) -> list[str | None]:
        self.mget_calls.append(list(keys))
        return await super().mget(keys, *args)


class BrokenRedis(FakeAsyncRedis):
    async def mget(self, keys: Any, *args: str) -> list[str | None]:
        raise ConnectionError("redis down")


@dataclass
class Upstream:
    """按（模型 id，API Key）固定报错的假上游，其余请求返回 ok。"""

    failures: dict[tuple[str, str], ModelGatewayError] = field(default_factory=dict)
    calls: list[tuple[str, str | None]] = field(default_factory=list)

    async def __call__(self, cand: ResolvedCandidate, conn: Any) -> str:
        self.calls.append((cand.model.id, conn.api_key))
        exc = self.failures.get((cand.model.id, conn.api_key or ""))
        if exc is not None:
            raise exc
        return "ok"


def _cred(cred_id: str, *, priority: int = 0) -> CredentialSnapshot:
    return CredentialSnapshot(
        id=cred_id,
        provider_id=PROVIDER_ID,
        label=cred_id,
        secret_enc=CIPHER.encrypt(_secret(cred_id), aad=f"provider_credential:{cred_id}"),
        secret_prefix="sk-",
        priority=priority,
    )


def _secret(cred_id: str) -> str:
    return f"sk-{cred_id}"


def _provider(*creds: CredentialSnapshot) -> ProviderSnapshot:
    return ProviderSnapshot(
        id=PROVIDER_ID,
        preset_key="qwen",
        name="百炼",
        hosting_type=HostingType.DOMESTIC_CLOUD,
        data_residency=DataResidency.DOMESTIC,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=None,
        rerank_protocol=None,
        dialect=DialectKind.STANDARD,
        auth_type=AuthType.BEARER,
        base_url="https://api.example.com/v1",
        credentials=creds,
    )


def _model(model_id: str) -> ModelSnapshot:
    return ModelSnapshot(
        id=model_id,
        provider_id=PROVIDER_ID,
        category=ModelCategory.LLM,
        model_name=model_id,
        display_name=model_id,
        tier=ModelTier.BALANCED,
    )


def _engine(store: SpyStore, pool: CredentialPoolManager) -> ResilientExecutionEngine:
    return ResilientExecutionEngine(
        store=store, cipher=CIPHER, key_pool=pool, host_resolver=_public_resolver
    )


def _env(*creds: CredentialSnapshot) -> tuple[SpyStore, CredentialPoolManager, ProviderSnapshot]:
    store = SpyStore()
    provider = _provider(*creds)
    store.providers[provider.id] = provider
    for model_id in (MODEL_A, MODEL_B):
        store.models[model_id] = _model(model_id)
    return store, CredentialPoolManager(), provider


async def _run(
    engine: ResilientExecutionEngine,
    provider: ProviderSnapshot,
    upstream: Upstream,
    *model_ids: str,
) -> UnaryExecutionOutcome[str]:
    plan = [ResolvedCandidate(model=_model(mid), provider=provider) for mid in model_ids]
    return await engine.execute_unary(plan=plan, requested_target=model_ids[0], invoke_fn=upstream)


def _ids(ordered: list[CredentialSnapshot | None]) -> list[str]:
    return [c.id for c in ordered if c is not None]


def _rate_limited() -> ModelRateLimitedError:
    return ModelRateLimitedError("上游速率限制 (HTTP 429)", retry_after_seconds=RETRY_AFTER)


def _quota_exhausted() -> ModelCredentialError:
    return ModelCredentialError("接口额度用尽", exhausted=True, cooldown_scope=CooldownScope.MODEL)


# ---------------------------------------------------------------- 执行内核


async def test_rate_limited_model_skips_its_only_key_while_other_model_keeps_it() -> None:
    store, pool, provider = _env(_cred("c1"))
    engine = _engine(store, pool)
    upstream = Upstream({(MODEL_A, _secret("c1")): _rate_limited()})

    with pytest.raises(ModelRateLimitedError):
        await _run(engine, provider, upstream, MODEL_A)
    # 冷却期内 A 没有可用 Key，不再请求上游
    with pytest.raises(ModelCredentialError) as no_key:
        await _run(engine, provider, upstream, MODEL_A)
    assert no_key.value.code == "MODEL_CREDENTIAL_EXHAUSTED"
    assert len(upstream.calls) == 1

    outcome = await _run(engine, provider, upstream, MODEL_B)
    assert outcome.credential is not None
    assert outcome.credential.id == "c1"
    assert store.cooldowns == []
    assert store.providers[PROVIDER_ID].credentials[0].status == CredentialStatus.ENABLED


async def test_rate_limited_model_moves_to_other_key_and_other_model_keeps_first_key() -> None:
    store, pool, provider = _env(_cred("c1"), _cred("c2", priority=1))
    engine = _engine(store, pool)
    upstream = Upstream({(MODEL_A, _secret("c1")): _rate_limited()})

    first = await _run(engine, provider, upstream, MODEL_A)
    assert (first.route_trace.transition, first.route_trace.credential_id) == ("key_failover", "c2")

    upstream.calls.clear()
    again = await _run(engine, provider, upstream, MODEL_A)
    assert again.route_trace.credential_id == "c2"
    assert upstream.calls == [(MODEL_A, _secret("c2"))]

    other = await _run(engine, provider, upstream, MODEL_B)
    assert other.route_trace.credential_id == "c1"


@pytest.mark.parametrize("error", [_rate_limited(), _quota_exhausted()])
async def test_primary_cooldown_falls_back_to_backup_model_on_same_key(
    error: ModelGatewayError,
) -> None:
    store, pool, provider = _env(_cred("c1"))
    upstream = Upstream({(MODEL_A, _secret("c1")): error})

    outcome = await _run(_engine(store, pool), provider, upstream, MODEL_A, MODEL_B)
    assert outcome.candidate.model.id == MODEL_B
    assert outcome.route_trace.credential_id == "c1"
    assert outcome.route_trace.transition == "degraded"
    assert store.cooldowns == []


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (ModelCredentialError("上游凭据鉴权失败 (HTTP 401)"), CredentialStatus.INVALID),
        (ModelCredentialError("账户欠费 (HTTP 402)", exhausted=True), CredentialStatus.EXHAUSTED),
    ],
)
async def test_credential_failure_blocks_every_model(
    error: ModelCredentialError, status: CredentialStatus
) -> None:
    store, pool, provider = _env(_cred("c1"))
    engine = _engine(store, pool)
    upstream = Upstream({(MODEL_A, _secret("c1")): error})

    with pytest.raises(ModelCredentialError):
        await _run(engine, provider, upstream, MODEL_A)
    with pytest.raises(ModelCredentialError) as on_b:
        await _run(engine, provider, upstream, MODEL_B)
    assert on_b.value.code == "MODEL_CREDENTIAL_EXHAUSTED"
    assert upstream.calls == [(MODEL_A, _secret("c1"))]
    assert store.cooldowns == [("c1", status)]
    assert store.providers[PROVIDER_ID].credentials[0].status == status


@pytest.mark.parametrize(
    ("error", "writes_row"),
    [
        (_rate_limited(), False),
        (_quota_exhausted(), False),
        (ModelCredentialError("401"), True),
        (ModelCredentialError("402", exhausted=True), True),
        (LocalRateLimitedError("本地令牌桶不够", retry_after_seconds=1.0), False),
    ],
)
async def test_only_credential_scope_writes_credential_row(
    error: ModelGatewayError, writes_row: bool
) -> None:
    store, pool, _ = _env(_cred("c1"))
    await _engine(store, pool).handle_cred_error(_cred("c1"), error, model_id=MODEL_A)
    assert bool(store.cooldowns) is writes_row


async def test_local_rate_limit_does_not_cool_down_any_scope() -> None:
    redis = FakeAsyncRedis()
    store = SpyStore()
    pool = CredentialPoolManager(redis_client=redis)
    provider = _provider(_cred("c1"))
    error = LocalRateLimitedError("本地令牌桶不够", retry_after_seconds=1.0)
    assert error.switch_key_eligible is False

    await _engine(store, pool).handle_cred_error(_cred("c1"), error, model_id=MODEL_A)
    for model_id in (MODEL_A, MODEL_B, None):
        ordered = await pool.select_ordered_credentials_async(provider, model_id=model_id)
        assert _ids(ordered) == ["c1"]
    assert store.cooldowns == []
    assert await redis.get("mh:cred:cd:c1") is None
    assert await redis.get(f"mh:cred:cd:c1:m:{MODEL_A}") is None


# ---------------------------------------------------------------- Key 池与 Redis


async def test_model_cooldown_is_shared_across_pools_and_expires_with_ttl() -> None:
    clock = ManualClock()
    redis = FakeAsyncRedis(clock=clock)
    pool_a = CredentialPoolManager(redis_client=redis, clock=clock)
    pool_b = CredentialPoolManager(redis_client=redis, clock=clock)
    provider = _provider(_cred("c1"), _cred("c2", priority=1))

    status, _ = await pool_a.mark_failure_async("c1", _rate_limited(), model_id=MODEL_A)
    assert status == CredentialStatus.COOLDOWN
    assert await redis.ttl(f"mh:cred:cd:c1:m:{MODEL_A}") == RETRY_AFTER
    assert await redis.ttl("mh:cred:cd:c1") == -2

    on_a = await pool_b.select_ordered_credentials_async(provider, model_id=MODEL_A)
    assert _ids(on_a) == ["c2"]
    # 读到后在本进程同步摘除一小段时间，同步路径也看得到
    assert _ids(pool_b.select_ordered_credentials(provider, model_id=MODEL_A)) == ["c2"]
    on_b = await pool_b.select_ordered_credentials_async(provider, model_id=MODEL_B)
    assert _ids(on_b) == ["c1", "c2"]
    # 不给模型 id 只按凭据级判断
    assert _ids(await pool_b.select_ordered_credentials_async(provider)) == ["c1", "c2"]

    clock.advance(RETRY_AFTER + 1)
    assert await redis.get(f"mh:cred:cd:c1:m:{MODEL_A}") is None
    for pool in (pool_a, pool_b):
        ordered = await pool.select_ordered_credentials_async(provider, model_id=MODEL_A)
        assert _ids(ordered) == ["c1", "c2"]


async def test_credential_cooldown_is_shared_across_pools_for_every_model() -> None:
    clock = ManualClock()
    redis = FakeAsyncRedis(clock=clock)
    pool_a = CredentialPoolManager(redis_client=redis, clock=clock)
    pool_b = CredentialPoolManager(redis_client=redis, clock=clock)
    provider = _provider(_cred("c1"), _cred("c2", priority=1))

    status, _ = await pool_a.mark_failure_async("c1", ModelCredentialError("401"), model_id=MODEL_A)
    assert status == CredentialStatus.INVALID
    assert await redis.ttl("mh:cred:cd:c1") == LONG_COOLDOWN
    assert await redis.get(f"mh:cred:cd:c1:m:{MODEL_A}") is None
    for model_id in (MODEL_A, MODEL_B, None):
        ordered = await pool_b.select_ordered_credentials_async(provider, model_id=model_id)
        assert _ids(ordered) == ["c2"]


async def test_cooldown_lookup_is_one_mget_round_trip() -> None:
    redis = CountingRedis()
    pool = CredentialPoolManager(redis_client=redis)
    provider = _provider(_cred("c1"), _cred("c2"), _cred("c3"))

    await pool.select_ordered_credentials_async(provider, model_id=MODEL_A)
    assert redis.get_calls == 0
    assert len(redis.mget_calls) == 1
    assert sorted(redis.mget_calls[0]) == sorted(
        [f"mh:cred:cd:{c}" for c in ("c1", "c2", "c3")]
        + [f"mh:cred:cd:{c}:m:{MODEL_A}" for c in ("c1", "c2", "c3")]
    )

    await pool.select_ordered_credentials_async(provider)
    assert len(redis.mget_calls) == 2
    assert len(redis.mget_calls[-1]) == len(provider.credentials)


async def test_redis_read_failure_falls_back_to_local_view() -> None:
    pool = CredentialPoolManager(redis_client=BrokenRedis())
    provider = _provider(_cred("c1"), _cred("c2", priority=1))
    pool.mark_failure("c1", _rate_limited(), model_id=MODEL_A)

    ordered = await pool.select_ordered_credentials_async(provider, model_id=MODEL_A)
    assert _ids(ordered) == ["c2"]


async def test_long_isolation_is_not_shortened_by_later_short_cooldown() -> None:
    clock = ManualClock()
    pool = CredentialPoolManager(clock=clock)
    provider = _provider(_cred("c1"))

    pool.mark_failure("c1", _quota_exhausted(), model_id=MODEL_A)
    pool.mark_failure("c1", _rate_limited(), model_id=MODEL_A)
    clock.advance(RETRY_AFTER + 1)
    with pytest.raises(ModelCredentialError):
        pool.select_ordered_credentials(provider, model_id=MODEL_A)
    assert _ids(pool.select_ordered_credentials(provider, model_id=MODEL_B)) == ["c1"]

    clock.advance(LONG_COOLDOWN)
    assert _ids(pool.select_ordered_credentials(provider, model_id=MODEL_A)) == ["c1"]


async def test_model_scope_without_model_id_falls_back_to_credential_level() -> None:
    pool = CredentialPoolManager()
    provider = _provider(_cred("c1"), _cred("c2", priority=1))

    pool.mark_failure("c1", _rate_limited())
    for model_id in (MODEL_A, MODEL_B, None):
        assert _ids(pool.select_ordered_credentials(provider, model_id=model_id)) == ["c2"]


async def test_clear_state_drops_local_model_records_and_known_redis_keys() -> None:
    redis = FakeAsyncRedis()
    pool = CredentialPoolManager(redis_client=redis)
    provider = _provider(_cred("c1"), _cred("c2", priority=1))
    for model_id in (MODEL_A, MODEL_B):
        await pool.mark_failure_async("c1", _quota_exhausted(), model_id=model_id)
    await pool.mark_failure_async("c2", _rate_limited(), model_id=MODEL_A)

    await pool.clear_state_async("c1")
    for model_id in (MODEL_A, MODEL_B):
        assert await redis.get(f"mh:cred:cd:c1:m:{model_id}") is None
    assert _ids(await pool.select_ordered_credentials_async(provider, model_id=MODEL_B)) == [
        "c1",
        "c2",
    ]
    # 别的凭据的模型级冷却不受影响
    assert _ids(await pool.select_ordered_credentials_async(provider, model_id=MODEL_A)) == ["c1"]


# ---------------------------------------------------------------- 百度文档解析


@pytest.mark.parametrize("code", [17, 19, 282005])
async def test_baidu_quota_exhaustion_only_blocks_that_model(code: int) -> None:
    redis = FakeAsyncRedis()
    pool = CredentialPoolManager(redis_client=redis)
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(error_body(code)))
    fake.queue(UNLIMITED, "submit", reply(submit_body("task-backup")))
    # 主备模型挂在同一个供应商、同一把凭据上
    env = await build_baidu_env(
        httpx.MockTransport(fake), models=(PADDLE, UNLIMITED), key_pool=pool
    )
    route = await env.svc.create_route(
        ModelRouteCreateIn(
            alias="@doc-ocr",
            category=ModelCategory.OCR_DOC,
            primary_model_id=env.model_ids[PADDLE],
            fallback_model_ids=[env.model_ids[UNLIMITED]],
        )
    )
    provider = await env.store.get_provider(env.provider_ids[0])
    assert provider is not None
    cred_id = provider.credentials[0].id

    handle = await env.svc.submit_document_parse_job(
        DocumentParseJobRequest(model_or_route=route.alias, file_bytes=PDF_BYTES, filename="a.pdf")
    )
    assert (handle.model_id, handle.credential_id) == (env.model_ids[UNLIMITED], cred_id)

    refreshed = await env.store.get_provider(env.provider_ids[0])
    assert refreshed is not None
    assert refreshed.credentials[0].status == CredentialStatus.ENABLED
    paddle_key = f"mh:cred:cd:{cred_id}:m:{env.model_ids[PADDLE]}"
    assert await redis.ttl(paddle_key) == LONG_COOLDOWN
    assert await redis.get(f"mh:cred:cd:{cred_id}") is None
    with pytest.raises(ModelCredentialError):
        pool.select_ordered_credentials(refreshed, model_id=env.model_ids[PADDLE])
    on_unlimited = pool.select_ordered_credentials(refreshed, model_id=env.model_ids[UNLIMITED])
    assert _ids(on_unlimited) == [cred_id]
