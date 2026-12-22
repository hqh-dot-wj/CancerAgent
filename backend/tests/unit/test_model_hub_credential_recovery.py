"""凭据恢复：额度用尽冷却过后再试，失效一直挡住，调用成功复位凭据行，读接口按有效状态显示。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.model_hub.domain import (
    AuthType,
    CredentialStatus,
    DataResidency,
    DialectKind,
    HostingType,
    ModelCategory,
    ModelCredentialError,
    ModelRateLimitedError,
    ModelTier,
    ProtocolKind,
)
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    ModelSnapshot,
    ProviderSnapshot,
    ResolvedCandidate,
)
from app.model_hub.execution import ResilientExecutionEngine
from app.model_hub.gateway import ModelGateway
from app.model_hub.routing import CredentialPoolManager
from app.model_hub.routing.key_pool import effective_credential_status
from app.model_hub.service import ModelHubService
from tests.conftest import FakeAsyncRedis
from tests.helpers.model_hub_doc_jobs_baidu import new_cipher
from tests.unit.test_model_hub_gateway_and_admin import InMemoryModelHubStore

pytestmark = pytest.mark.unit

PROVIDER_ID = "prv_rc"
MODEL_A = "mdl_rc_a"
MODEL_B = "mdl_rc_b"
RETRY_AFTER = 30
REPEAT = 3
CIPHER = new_cipher()
NOW = datetime(2026, 12, 21, 8, 0, tzinfo=UTC)
PAST = NOW - timedelta(minutes=1)
FUTURE = NOW + timedelta(minutes=30)


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


def _cred(
    cred_id: str = "c1",
    *,
    status: CredentialStatus = CredentialStatus.ENABLED,
    cooldown_until: datetime | None = None,
) -> CredentialSnapshot:
    return CredentialSnapshot(
        id=cred_id,
        provider_id=PROVIDER_ID,
        label=cred_id,
        secret_enc=CIPHER.encrypt(f"sk-{cred_id}", aad=f"provider_credential:{cred_id}"),
        secret_prefix="sk-",
        status=status,
        cooldown_until=cooldown_until,
    )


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


def _model(model_id: str = MODEL_A) -> ModelSnapshot:
    return ModelSnapshot(
        id=model_id,
        provider_id=PROVIDER_ID,
        category=ModelCategory.LLM,
        model_name=model_id,
        display_name=model_id,
        tier=ModelTier.BALANCED,
    )


class SpyStore(InMemoryModelHubStore):
    """记下每次写凭据状态；broken 时写库抛错，模拟数据库不可用。"""

    def __init__(self, *, broken: bool = False) -> None:
        super().__init__()
        self.writes: list[tuple[str, CredentialStatus]] = []
        self.broken = broken

    async def mark_credential_cooldown(
        self,
        credential_id: str,
        *,
        status: CredentialStatus,
        cooldown_until: datetime | None,
        error_message: str,
    ) -> None:
        if self.broken:
            raise ConnectionError("db down")
        self.writes.append((credential_id, status))
        await super().mark_credential_cooldown(
            credential_id, status=status, cooldown_until=cooldown_until, error_message=error_message
        )

    async def reset_credential_status(self, credential_id: str) -> None:
        if self.broken:
            raise ConnectionError("db down")
        self.writes.append((credential_id, CredentialStatus.ENABLED))
        await super().reset_credential_status(credential_id)


@dataclass
class Env:
    store: SpyStore
    pool: CredentialPoolManager
    redis: FakeAsyncRedis
    engine: ResilientExecutionEngine
    provider: ProviderSnapshot


def _env(*creds: CredentialSnapshot, broken: bool = False) -> Env:
    store = SpyStore(broken=broken)
    provider = _provider(*creds)
    store.providers[provider.id] = provider
    redis = FakeAsyncRedis()
    pool = CredentialPoolManager(redis_client=redis)
    engine = ResilientExecutionEngine(
        store=store, cipher=CIPHER, key_pool=pool, host_resolver=_public_resolver
    )
    return Env(store, pool, redis, engine, provider)


@dataclass
class Upstream:
    calls: list[str | None] = field(default_factory=list)

    async def __call__(self, cand: ResolvedCandidate, conn: Any) -> str:
        _ = cand
        self.calls.append(conn.api_key)
        return "ok"


async def _run(env: Env, model_id: str = MODEL_A, **kwargs: Any) -> str | None:
    plan = [ResolvedCandidate(model=_model(model_id), provider=env.provider)]
    outcome = await env.engine.execute_unary(
        plan=plan, requested_target=model_id, invoke_fn=Upstream(), **kwargs
    )
    return outcome.route_trace.credential_id


def _row(env: Env, cred_id: str = "c1") -> CredentialSnapshot:
    return next(c for c in env.store.providers[PROVIDER_ID].credentials if c.id == cred_id)


# ---------------------------------------------------------------- 选 Key 与有效状态


@pytest.mark.parametrize(
    ("status", "until", "usable"),
    [
        (CredentialStatus.EXHAUSTED, FUTURE, False),
        (CredentialStatus.EXHAUSTED, PAST, True),
        (CredentialStatus.COOLDOWN, PAST, True),
        (CredentialStatus.INVALID, PAST, False),
        (CredentialStatus.INVALID, None, False),
        (CredentialStatus.DISABLED, None, False),
    ],
)
def test_row_status_blocks_only_until_cooldown_for_recoverable_states(
    status: CredentialStatus, until: datetime | None, usable: bool
) -> None:
    pool = CredentialPoolManager()
    cred = _cred(status=status, cooldown_until=until)
    assert pool.is_available(cred, now_utc=NOW) is usable


async def test_exhausted_credential_is_tried_again_after_cooldown() -> None:
    env = _env(_cred(status=CredentialStatus.EXHAUSTED, cooldown_until=PAST))
    assert await _run(env) == "c1"


async def test_invalid_credential_stays_blocked_after_cooldown() -> None:
    env = _env(_cred(status=CredentialStatus.INVALID, cooldown_until=PAST))
    with pytest.raises(ModelCredentialError):
        await _run(env)


@pytest.mark.parametrize(
    ("status", "until", "shown"),
    [
        (CredentialStatus.COOLDOWN, PAST, CredentialStatus.ENABLED),
        (CredentialStatus.EXHAUSTED, PAST, CredentialStatus.ENABLED),
        (CredentialStatus.COOLDOWN, FUTURE, CredentialStatus.COOLDOWN),
        (CredentialStatus.EXHAUSTED, FUTURE, CredentialStatus.EXHAUSTED),
        (CredentialStatus.INVALID, PAST, CredentialStatus.INVALID),
        (CredentialStatus.DISABLED, PAST, CredentialStatus.DISABLED),
        (CredentialStatus.ENABLED, None, CredentialStatus.ENABLED),
    ],
)
def test_effective_status(
    status: CredentialStatus, until: datetime | None, shown: CredentialStatus
) -> None:
    assert effective_credential_status(_cred(status=status, cooldown_until=until), NOW) == shown


async def test_list_providers_shows_effective_status_without_writing() -> None:
    # 读接口按当前时刻算，这里用真实时间
    now = datetime.now(tz=UTC)
    store = SpyStore()
    store.providers[PROVIDER_ID] = _provider(
        _cred("c1", status=CredentialStatus.COOLDOWN, cooldown_until=now - timedelta(minutes=1)),
        _cred("c2", status=CredentialStatus.EXHAUSTED, cooldown_until=now + timedelta(hours=1)),
        _cred("c3", status=CredentialStatus.INVALID, cooldown_until=now - timedelta(minutes=1)),
    )
    gateway = ModelGateway(store=store, cipher=CIPHER, host_resolver=_public_resolver)
    svc = ModelHubService(store=store, gateway=gateway, cipher=CIPHER)

    (listed,) = await svc.list_providers()
    shown = {c.id: c.status for c in listed.credentials}
    assert shown == {
        "c1": CredentialStatus.ENABLED,
        "c2": CredentialStatus.EXHAUSTED,
        "c3": CredentialStatus.INVALID,
    }
    assert store.writes == []
    assert _row_of(store, "c1").status == CredentialStatus.COOLDOWN


def _row_of(store: SpyStore, cred_id: str) -> CredentialSnapshot:
    return next(c for c in store.providers[PROVIDER_ID].credentials if c.id == cred_id)


# ---------------------------------------------------------------- 调用成功后复位


@pytest.mark.parametrize("status", [CredentialStatus.COOLDOWN, CredentialStatus.EXHAUSTED])
async def test_success_resets_recovered_credential_row(status: CredentialStatus) -> None:
    env = _env(_cred(status=status, cooldown_until=PAST))

    assert await _run(env) == "c1"
    assert env.store.writes == [("c1", CredentialStatus.ENABLED)]
    row = _row(env)
    assert (row.status, row.cooldown_until) == (CredentialStatus.ENABLED, None)


async def test_success_with_enabled_credential_does_not_write() -> None:
    env = _env(_cred())
    for _ in range(REPEAT):
        assert await _run(env) == "c1"
    assert env.store.writes == []


async def test_success_never_reenables_disabled_credential() -> None:
    # 轮询作业会指定原凭据，即使它已被停用也照用；成功也不能把它重新启用
    env = _env(_cred(status=CredentialStatus.DISABLED), _cred("c2"))
    assert await _run(env, preferred_credential_id="c1") == "c1"
    assert env.store.writes == []
    assert _row(env).status == CredentialStatus.DISABLED


async def test_reset_failure_does_not_fail_the_call() -> None:
    env = _env(_cred(status=CredentialStatus.COOLDOWN, cooldown_until=PAST), broken=True)
    assert await _run(env) == "c1"


async def test_success_clears_credential_cooldown_but_keeps_model_cooldown() -> None:
    env = _env(_cred(status=CredentialStatus.COOLDOWN, cooldown_until=PAST))
    limited = ModelRateLimitedError("429", retry_after_seconds=RETRY_AFTER)
    await env.pool.mark_failure_async("c1", limited, model_id=MODEL_A)
    # 别的实例记的凭据级冷却键：选 Key 时会挡住，这里直接验证复位会删掉它
    await env.redis.set("mh:cred:cd:c1", "cooldown", ex=RETRY_AFTER)
    await env.pool.clear_credential_cooldown_async("c1")
    assert await env.redis.get("mh:cred:cd:c1") is None

    assert await _run(env, MODEL_B) == "c1"
    assert env.store.writes == [("c1", CredentialStatus.ENABLED)]
    assert await env.redis.get(f"mh:cred:cd:c1:m:{MODEL_A}") is not None
    with pytest.raises(ModelCredentialError):
        await env.pool.select_ordered_credentials_async(
            replace(env.provider, credentials=(_row(env),)), model_id=MODEL_A
        )


async def test_stream_success_resets_recovered_credential() -> None:
    env = _env(_cred(status=CredentialStatus.EXHAUSTED, cooldown_until=PAST))

    async def _chunks(_cand: ResolvedCandidate, _conn: Any) -> AsyncIterator[str]:
        for chunk in ("a", "b"):
            yield chunk

    plan = [ResolvedCandidate(model=_model(), provider=env.provider)]
    items = [
        item
        async for item, *_ in env.engine.execute_guarded_stream(
            plan=plan, requested_target=MODEL_A, open_stream_fn=_chunks
        )
    ]
    assert items == ["a", "b"]
    assert env.store.writes == [("c1", CredentialStatus.ENABLED)]
    assert _row(env).status == CredentialStatus.ENABLED
