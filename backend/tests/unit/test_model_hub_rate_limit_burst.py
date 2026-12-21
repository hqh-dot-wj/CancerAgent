"""限流与凭据录入：预设默认限流、burst 突发量、本地限流不冷却凭据、百度 AIP 凭据校验。"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.core.redis import RateLimitDecision, TokenBucketLimiter
from app.model_hub.domain import CredentialStatus, ModelCategory, ModelRateLimitedError
from app.model_hub.domain.exceptions import LocalRateLimitedError
from app.model_hub.domain.snapshots import ModelSnapshot, ProviderSnapshot, ResolvedCandidate
from app.model_hub.execution import ResilientExecutionEngine
from app.model_hub.gateway import ModelGateway
from app.model_hub.routing import CredentialPoolManager
from app.model_hub.schemas import (
    MAX_RATE_LIMIT_BURST,
    CredentialCreateIn,
    ModelCreateIn,
    ProviderCreateIn,
)
from app.model_hub.service import ModelHubService
from tests.conftest import FakeAsyncRedis
from tests.helpers.model_hub_doc_jobs_baidu import API_KEY, CREDENTIAL_JSON, SECRET_KEY, new_cipher
from tests.unit.test_model_hub_gateway_and_admin import InMemoryModelHubStore

pytestmark = pytest.mark.unit

FROZEN_MS = 1_000_000
BAIDU_BURST = 2


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


class SpyLimiter(TokenBucketLimiter):
    """记下每次申请的桶参数；时间冻结，判定走 FakeAsyncRedis 模拟的令牌桶脚本。"""

    def __init__(self) -> None:
        super().__init__(FakeAsyncRedis())
        self.calls: list[tuple[int, float]] = []

    async def consume(
        self,
        bucket_id: str,
        *,
        capacity: int,
        refill_rate_per_sec: float,
        cost: int = 1,
        now_ms: int | None = None,
    ) -> RateLimitDecision:
        self.calls.append((capacity, refill_rate_per_sec))
        return await super().consume(
            bucket_id,
            capacity=capacity,
            refill_rate_per_sec=refill_rate_per_sec,
            cost=cost,
            now_ms=FROZEN_MS if now_ms is None else now_ms,
        )


def _service(store: InMemoryModelHubStore) -> ModelHubService:
    cipher = new_cipher()
    gateway = ModelGateway(store=store, cipher=cipher, host_resolver=_public_resolver)
    return ModelHubService(
        store=store, gateway=gateway, cipher=cipher, host_resolver=_public_resolver
    )


async def _qwen_model(
    svc: ModelHubService,
    store: InMemoryModelHubStore,
    *,
    provider_limits: dict[str, int],
    model_limits: dict[str, int] | None = None,
) -> tuple[ProviderSnapshot, ModelSnapshot]:
    provider = await svc.create_provider(
        ProviderCreateIn(
            preset_key="qwen", name="百炼", initial_api_key="sk-a-0001", rate_limits=provider_limits
        )
    )
    await svc.add_credential(provider.id, CredentialCreateIn(label="backup", api_key="sk-b-0002"))
    model = await svc.create_model(
        ModelCreateIn(
            provider_id=provider.id,
            category=ModelCategory.LLM,
            model_name="qwen-plus",
            display_name="qwen-plus",
            rate_limits=model_limits or {},
        )
    )
    return store.providers[provider.id], store.models[model.id]


async def test_preset_default_rate_limits_apply_only_when_request_leaves_them_empty() -> None:
    svc = _service(InMemoryModelHubStore())
    baidu = await svc.create_provider(
        ProviderCreateIn(preset_key="baidu-aip", name="百度", initial_api_key=CREDENTIAL_JSON)
    )
    explicit = await svc.create_provider(
        ProviderCreateIn(preset_key="baidu-aip", name="百度-自定", rate_limits={"rpm": 60})
    )
    qwen = await svc.create_provider(ProviderCreateIn(preset_key="qwen", name="百炼"))

    assert baidu.rate_limits == {"rpm": 120, "burst": BAIDU_BURST}
    assert explicit.rate_limits == {"rpm": 60}
    assert qwen.rate_limits == {}


@pytest.mark.parametrize(
    "secret",
    [
        "not-json",
        json.dumps({"api_key": API_KEY}),
        json.dumps({"api_key": API_KEY, "secret_key": "  "}),
        json.dumps([API_KEY, SECRET_KEY]),
    ],
)
async def test_malformed_baidu_credential_is_rejected_before_storing(secret: str) -> None:
    store = InMemoryModelHubStore()
    svc = _service(store)
    with pytest.raises(AppError) as on_create:
        await svc.create_provider(
            ProviderCreateIn(preset_key="baidu-aip", name="百度", initial_api_key=secret)
        )
    assert store.providers == {}

    provider = await svc.create_provider(ProviderCreateIn(preset_key="baidu-aip", name="百度"))
    with pytest.raises(AppError) as on_add:
        await svc.add_credential(provider.id, CredentialCreateIn(api_key=secret))
    assert store.providers[provider.id].credentials == ()

    for exc in (on_create.value, on_add.value):
        assert (exc.status_code, exc.code) == (400, "INVALID_BAIDU_AIP_CREDENTIAL")
        assert API_KEY not in f"{exc} {exc.detail}"
        assert exc.__cause__ is None
        assert exc.__suppress_context__ is True


async def test_wellformed_baidu_credential_is_stored() -> None:
    store = InMemoryModelHubStore()
    svc = _service(store)
    provider = await svc.create_provider(ProviderCreateIn(preset_key="baidu-aip", name="百度"))
    cred = await svc.add_credential(provider.id, CredentialCreateIn(api_key=CREDENTIAL_JSON))
    assert [c.id for c in store.providers[provider.id].credentials] == [cred.id]


@pytest.mark.parametrize("burst", [0, -1, MAX_RATE_LIMIT_BURST + 1])
def test_burst_must_be_positive_and_bounded(burst: int) -> None:
    limits = {"rpm": 120, "burst": burst}
    with pytest.raises(ValidationError):
        ProviderCreateIn(name="x", rate_limits=limits)
    with pytest.raises(ValidationError):
        ModelCreateIn(
            provider_id="prv_1",
            category=ModelCategory.LLM,
            model_name="m",
            display_name="m",
            rate_limits=limits,
        )


def test_valid_burst_and_other_keys_pass_through() -> None:
    limits = {"rpm": 120, "burst": MAX_RATE_LIMIT_BURST, "concurrency": 8}
    assert ProviderCreateIn(name="x", rate_limits=limits).rate_limits == limits
    assert ProviderCreateIn(name="x", rate_limits={"rpm": 120}).rate_limits == {"rpm": 120}


@pytest.mark.parametrize(
    ("provider_limits", "model_limits", "bucket"),
    [
        ({"rpm": 120, "burst": 2}, {}, (2, 2.0)),
        # 不配 burst 保持原算法：rpm // 6，至少 5 个
        ({"rpm": 120}, {}, (20, 2.0)),
        ({"rpm": 12}, {}, (5, 0.2)),
        # 突发量不超过一分钟的总量
        ({"rpm": 10, "burst": 50}, {}, (10, 10 / 60)),
        # 模型级优先，没配的键再看供应商级
        ({"rpm": 120, "burst": 2}, {"burst": 4}, (4, 2.0)),
        ({"rpm": 120, "burst": 2}, {"rpm": 600}, (2, 10.0)),
    ],
)
async def test_bucket_capacity_follows_burst(
    provider_limits: dict[str, int], model_limits: dict[str, int], bucket: tuple[int, float]
) -> None:
    store = InMemoryModelHubStore()
    provider, model = await _qwen_model(
        _service(store), store, provider_limits=provider_limits, model_limits=model_limits
    )
    limiter = SpyLimiter()
    engine = ResilientExecutionEngine(store=store, cipher=new_cipher(), limiter=limiter)

    await engine.check_rate_limit(provider, model)
    capacity, rate = limiter.calls[-1]
    assert capacity == bucket[0]
    assert rate == pytest.approx(bucket[1])


async def test_local_bucket_exhaustion_does_not_cool_or_switch_credentials() -> None:
    store = InMemoryModelHubStore()
    provider, model = await _qwen_model(
        _service(store), store, provider_limits={"rpm": 120, "burst": BAIDU_BURST}
    )
    limiter = SpyLimiter()
    pool = CredentialPoolManager()
    engine = ResilientExecutionEngine(
        store=store,
        cipher=new_cipher(),
        limiter=limiter,
        key_pool=pool,
        host_resolver=_public_resolver,
    )
    invoked: list[str | None] = []

    async def _invoke(_cand: ResolvedCandidate, conn: object) -> str:
        invoked.append(getattr(conn, "api_key", None))
        return "ok"

    plan = [ResolvedCandidate(model=model, provider=provider)]
    for _ in range(BAIDU_BURST):
        await engine.execute_unary(plan=plan, requested_target=model.id, invoke_fn=_invoke)
    with pytest.raises(LocalRateLimitedError) as exc_info:
        await engine.execute_unary(plan=plan, requested_target=model.id, invoke_fn=_invoke)

    # 对外仍是 429 限流；第三次只查了一次桶，没有换 Key 重试，也没有冷却任何凭据
    assert isinstance(exc_info.value, ModelRateLimitedError)
    assert (exc_info.value.status_code, exc_info.value.code) == (429, "MODEL_RATE_LIMITED")
    assert len(invoked) == BAIDU_BURST
    assert len(limiter.calls) == BAIDU_BURST + 1
    now = datetime.now(tz=UTC)
    creds = store.providers[provider.id].credentials
    assert [c.status for c in creds] == [CredentialStatus.ENABLED] * len(creds)
    assert all(pool.is_available(c, now_utc=now) for c in creds)
