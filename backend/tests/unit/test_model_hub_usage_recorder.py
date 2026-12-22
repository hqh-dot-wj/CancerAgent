"""失败调用的计量（docs/design/model-hub-v2.md 第 4 节）：失败也记一行，同一次失败不记两行。

真实库上的独立事务、查询向量缓存见 tests/integration/test_model_hub_usage_attribution_pg.py。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from app.core.cache import CacheClient
from app.core.config import Settings
from app.core.errors import AppError
from app.core.telemetry import TelemetryManager
from app.core.utils.json_util import loads
from app.model_hub.doc_jobs import DocumentParseJobRunner, JobRunnerDeps
from app.model_hub.domain import (
    AttributionContext,
    AuthType,
    CanonicalMessage,
    ChatRequest,
    ChatStreamEvent,
    DataResidency,
    DialectKind,
    DocumentParseJobRequest,
    EmbedInputKind,
    EmbedRequest,
    HostingType,
    ModelCategory,
    ModelTier,
    ModelUpstreamUnavailableError,
    ProtocolKind,
    RouteDecisionTrace,
    SpeechAudioChunk,
    SpeechSynthesizeRequest,
    UsageLogRecord,
    UsagePurpose,
)
from app.model_hub.domain.exceptions import FailedAttempt
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    EmbeddingSpaceSnapshot,
    ModelSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)
from app.model_hub.gateway import ModelGateway, pin_credential
from app.model_hub.service import ModelHubService
from app.model_hub.usage_recorder import (
    CallTarget,
    MeteredGateway,
    StreamMark,
    UsageFailureRecorder,
)
from tests.helpers.model_hub_doc_jobs_baidu import new_cipher
from tests.unit.test_model_hub_gateway_and_admin import FakeAsyncCacheRedis, InMemoryModelHubStore

pytestmark = pytest.mark.unit

CIPHER = new_cipher()
PROVIDER_ID = "prv_ur"
PRESET = "qwen"
PRIMARY = "mdl_ur_primary"
BACKUP = "mdl_ur_backup"
EMBED = "mdl_ur_embed"
ROUTE = "@chat"
SPACE_ID = 7
DIMS = 4
KB_ID = "kb-1"
DOC_ID = "doc-1"
PROMPT_TOKENS = 6
COMPLETION_TOKENS = 3
EMBED_TOKENS = 5
UNAVAILABLE = 503
ATTR = AttributionContext(
    user_id="u1", kb_id=KB_ID, document_id=DOC_ID, purpose=UsagePurpose.QUESTION_GENERATE
)


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


def _cred(cred_id: str, priority: int) -> CredentialSnapshot:
    return CredentialSnapshot(
        id=cred_id,
        provider_id=PROVIDER_ID,
        label=cred_id,
        secret_enc=CIPHER.encrypt(f"sk-{cred_id}", aad=f"provider_credential:{cred_id}"),
        secret_prefix="sk-",
        priority=priority,
    )


def _provider() -> ProviderSnapshot:
    return ProviderSnapshot(
        id=PROVIDER_ID,
        preset_key=PRESET,
        name="百炼",
        hosting_type=HostingType.DOMESTIC_CLOUD,
        data_residency=DataResidency.DOMESTIC,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=ProtocolKind.OPENAI_COMPAT,
        rerank_protocol=None,
        dialect=DialectKind.STANDARD,
        auth_type=AuthType.BEARER,
        base_url="https://api.example.com/v1",
        credentials=(_cred("c1", 0), _cred("c2", 1)),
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
    """按模型名决定成败；记下每次请求用的模型和 Key。"""

    failing: set[str] = field(default_factory=set)
    seen: list[tuple[str, str]] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = loads(request.content)
        model = str(body["model"])
        self.seen.append((model, request.headers.get("authorization", "")))
        if model in self.failing:
            return httpx.Response(UNAVAILABLE, json={"error": {"message": "busy"}})
        if request.url.path.endswith("/embeddings"):
            data = [{"index": i, "embedding": [0.5] * DIMS} for i, _ in enumerate(body["input"])]
            usage = {"prompt_tokens": EMBED_TOKENS}
            return httpx.Response(200, json={"data": data, "usage": usage})
        chat_usage = {"prompt_tokens": PROMPT_TOKENS, "completion_tokens": COMPLETION_TOKENS}
        if body.get("stream"):
            sse = (
                'data: {"choices":[{"delta":{"content":"流"},"finish_reason":"stop"}],'
                f'"usage":{{"prompt_tokens":{PROMPT_TOKENS},'
                f'"completion_tokens":{COMPLETION_TOKENS}}}}}\n\ndata: [DONE]\n\n'
            )
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=sse.encode()
            )
        choice = {"message": {"content": "pong"}, "finish_reason": "stop"}
        return httpx.Response(200, json={"choices": [choice], "usage": chat_usage})


@dataclass
class Env:
    store: InMemoryModelHubStore
    gateway: ModelGateway
    svc: ModelHubService
    upstream: Upstream
    telemetry: TelemetryManager

    def calls(self, model: str, status: str) -> float:
        labels = {"provider": PRESET, "model": model, "status": status}
        return self.telemetry.registry.get_sample_value("ap_llm_calls_total", labels) or 0.0


def _env(settings: Settings, *failing: str, cache: CacheClient | None = None) -> Env:
    store = InMemoryModelHubStore()
    store.providers[PROVIDER_ID] = _provider()
    for model in (_model(PRIMARY), _model(BACKUP), _model(EMBED, ModelCategory.EMBEDDING)):
        store.models[model.id] = model
    store.routes[ROUTE] = RouteGroupSnapshot(
        id="rt_ur",
        alias=ROUTE,
        category=ModelCategory.LLM,
        primary_model_id=PRIMARY,
        fallback_model_ids=(BACKUP,),
    )
    store.spaces[SPACE_ID] = EmbeddingSpaceSnapshot(
        id=SPACE_ID, name="s", model_id=EMBED, model_version="v1", dims=DIMS
    )
    upstream = Upstream(failing={f"{m}-name" for m in failing})
    telemetry = TelemetryManager(settings)
    gateway = ModelGateway(
        store=store,
        cipher=CIPHER,
        cache=cache,
        telemetry=telemetry,
        host_resolver=_public_resolver,
        transport_override=httpx.MockTransport(upstream),
    )
    runner = DocumentParseJobRunner(
        JobRunnerDeps(store=store, cipher=CIPHER, host_resolver=_public_resolver)
    )
    svc = ModelHubService(store=store, gateway=gateway, cipher=CIPHER, doc_jobs=runner)
    return Env(store, gateway, svc, upstream, telemetry)


def _chat(target: str = ROUTE) -> ChatRequest:
    return ChatRequest(
        model_or_route=target, messages=(CanonicalMessage.user("你好"),), attribution=ATTR
    )


def _assert_attributed(row: UsageLogRecord, target: str = ROUTE) -> None:
    assert (row.kb_id, row.document_id, row.purpose) == (KB_ID, DOC_ID, "question_generate")
    assert (row.user_id, row.requested_target) == ("u1", target)


# ---------------------------------------------------------------- 单次调用


async def test_backup_success_records_one_ok_row_marked_degraded(test_settings: Settings) -> None:
    env = _env(test_settings, PRIMARY)

    resp = await env.svc.chat(_chat())

    assert resp.route_trace.resolved_model_id == BACKUP
    [row] = env.store.usage_logs
    assert (row.status, row.model_id, row.transition) == ("ok", BACKUP, "degraded")
    _assert_attributed(row)
    assert env.calls(f"{BACKUP}-name", "ok") == 1
    assert env.calls(f"{PRIMARY}-name", "error") == 0


async def test_all_candidates_failing_records_one_error_row_on_last_attempt(
    test_settings: Settings,
) -> None:
    env = _env(test_settings, PRIMARY, BACKUP)

    with pytest.raises(ModelUpstreamUnavailableError):
        await env.svc.chat(_chat())

    [row] = env.store.usage_logs
    assert (row.status, row.error_code, row.transition) == (
        "error",
        "MODEL_UPSTREAM_UNAVAILABLE",
        "failed",
    )
    assert (row.provider_id, row.model_id, row.credential_id) == (PROVIDER_ID, BACKUP, "c1")
    assert (row.input_tokens, row.output_tokens, row.cost_cny) == (0, 0, 0.0)
    assert row.latency_ms >= 0
    _assert_attributed(row)
    assert env.calls(f"{BACKUP}-name", "error") == 1
    tokens = env.telemetry.registry.get_sample_value(
        "ap_llm_tokens_total",
        {"provider": PRESET, "model": f"{BACKUP}-name", "direction": "input"},
    )
    assert tokens is None


async def test_missing_route_records_row_without_model(test_settings: Settings) -> None:
    env = _env(test_settings)

    with pytest.raises(AppError) as caught:
        await env.svc.chat(_chat("@missing"))

    [row] = env.store.usage_logs
    assert (row.provider_id, row.model_id, row.credential_id) == (None, None, None)
    assert (row.status, row.error_code, row.category) == ("error", caught.value.code, "llm")
    _assert_attributed(row, "@missing")
    unknown = env.telemetry.registry.get_sample_value(
        "ap_llm_calls_total", {"provider": "unknown", "model": "unknown", "status": "error"}
    )
    assert unknown == 1


async def test_success_row_carries_attribution_and_requested_target(
    test_settings: Settings,
) -> None:
    env = _env(test_settings)

    await env.svc.chat(_chat(PRIMARY))

    [row] = env.store.usage_logs
    assert (row.status, row.model_id, row.input_tokens) == ("ok", PRIMARY, PROMPT_TOKENS)
    _assert_attributed(row, PRIMARY)
    tokens = env.telemetry.registry.get_sample_value(
        "ap_llm_tokens_total",
        {"provider": PRESET, "model": f"{PRIMARY}-name", "direction": "input"},
    )
    assert tokens == PROMPT_TOKENS


async def test_document_parse_job_submit_failure_is_recorded(test_settings: Settings) -> None:
    env = _env(test_settings)
    request = DocumentParseJobRequest(
        model_or_route="@ocr", file_bytes=b"%PDF", filename="a.pdf", attribution=ATTR
    )

    with pytest.raises(AppError):
        await env.svc.submit_document_parse_job(request)

    [row] = env.store.usage_logs
    assert (row.category, row.status, row.model_id) == ("ocr_doc", "error", None)
    _assert_attributed(row, "@ocr")


async def test_embed_failure_targets_space(test_settings: Settings) -> None:
    env = _env(test_settings, EMBED)

    with pytest.raises(ModelUpstreamUnavailableError):
        await env.svc.embed(EmbedRequest(space_id=SPACE_ID, texts=("a",), attribution=ATTR))

    [row] = env.store.usage_logs
    assert (row.category, row.model_id, row.requested_target) == (
        "embedding",
        EMBED,
        f"space:{SPACE_ID}",
    )


# ---------------------------------------------------------------- 只记模型中心的错误、不记两行


class BrokenUsageStore(InMemoryModelHubStore):
    async def record_usage(self, entry: UsageLogRecord) -> None:
        _ = entry
        raise ConnectionError("db down")


def _target() -> CallTarget:
    return CallTarget(ModelCategory.LLM, PRIMARY, ATTR)


async def _raise(exc: BaseException) -> None:
    raise exc


async def test_other_exceptions_are_not_recorded() -> None:
    store = InMemoryModelHubStore()
    recorder = UsageFailureRecorder(store)

    with pytest.raises(ValueError, match="bug"):
        await recorder.guard(
            _raise(ValueError("bug")),
            category=ModelCategory.LLM,
            requested_target=PRIMARY,
            attribution=ATTR,
        )
    assert store.usage_logs == []


async def test_same_exception_through_two_guards_is_recorded_once() -> None:
    store = InMemoryModelHubStore()
    recorder = UsageFailureRecorder(store)
    exc = ModelUpstreamUnavailableError("busy")

    for _ in range(2):
        with pytest.raises(ModelUpstreamUnavailableError):
            await recorder.guard(
                _raise(exc),
                category=ModelCategory.LLM,
                requested_target=PRIMARY,
                attribution=ATTR,
            )
    assert len(store.usage_logs) == 1


async def test_recording_failure_keeps_original_error() -> None:
    recorder = UsageFailureRecorder(BrokenUsageStore())

    with pytest.raises(ModelUpstreamUnavailableError, match="busy"):
        await recorder.guard(
            _raise(ModelUpstreamUnavailableError("busy")),
            category=ModelCategory.LLM,
            requested_target=PRIMARY,
            attribution=ATTR,
        )


async def test_keyless_attempt_takes_provider_from_model() -> None:
    store = InMemoryModelHubStore()
    store.providers[PROVIDER_ID] = _provider()
    store.models[PRIMARY] = _model(PRIMARY)
    exc = ModelUpstreamUnavailableError("busy")
    exc.attempt = FailedAttempt(provider_id=None, model_id=PRIMARY, credential_id=None)

    await UsageFailureRecorder(store).record_failure(exc, _target(), started=0.0)

    [row] = store.usage_logs
    assert (row.provider_id, row.model_id, row.credential_id) == (PROVIDER_ID, PRIMARY, None)


# ---------------------------------------------------------------- 流式


TRACE = RouteDecisionTrace(
    requested_target=ROUTE,
    resolved_model_id=BACKUP,
    resolved_model_name=f"{BACKUP}-name",
    provider_id=PROVIDER_ID,
    credential_id="c2",
    endpoint_url="https://api.example.com/v1",
    transition="degraded",
)


@dataclass
class FakeStream:
    """先吐出给定的项再抛错；记下有没有被关闭。"""

    items: tuple[Any, ...]
    error: BaseException | None = None
    closed: bool = False

    async def run(self) -> AsyncIterator[Any]:
        try:
            for item in self.items:
                yield item
            if self.error is not None:
                raise self.error
        finally:
            self.closed = True


def _watch(event: ChatStreamEvent) -> StreamMark:
    return StreamMark(trace=event.route_trace, terminal=event.kind == "stream.end")


async def _drain(recorder: UsageFailureRecorder, fake: FakeStream) -> list[Any]:
    stream = recorder.guard_stream(fake.run(), target=_target(), watch=_watch)
    return [item async for item in stream]


async def test_mid_stream_error_records_one_row_on_streaming_channel() -> None:
    store = InMemoryModelHubStore()
    fake = FakeStream(
        items=(
            ChatStreamEvent(kind="stream.start", route_trace=TRACE),
            ChatStreamEvent(kind="text.delta", text_delta="半"),
        ),
        error=ModelUpstreamUnavailableError("断流"),
    )

    with pytest.raises(ModelUpstreamUnavailableError):
        await _drain(UsageFailureRecorder(store), fake)

    [row] = store.usage_logs
    assert (row.model_id, row.credential_id, row.status) == (BACKUP, "c2", "error")


async def test_error_after_terminal_item_is_not_recorded() -> None:
    store = InMemoryModelHubStore()
    fake = FakeStream(
        items=(ChatStreamEvent(kind="stream.end"),), error=ModelUpstreamUnavailableError("x")
    )

    with pytest.raises(ModelUpstreamUnavailableError):
        await _drain(UsageFailureRecorder(store), fake)
    assert store.usage_logs == []


async def test_consumer_stopping_early_closes_stream_without_row() -> None:
    store = InMemoryModelHubStore()
    fake = FakeStream(items=(ChatStreamEvent(kind="text.delta"), ChatStreamEvent(kind="x")))
    stream = UsageFailureRecorder(store).guard_stream(fake.run(), target=_target(), watch=_watch)

    async for _ in stream:
        break
    await stream.aclose()

    assert fake.closed
    assert store.usage_logs == []


async def test_chat_stream_through_service(test_settings: Settings) -> None:
    ok = _env(test_settings)
    events = [ev async for ev in ok.svc.chat_stream(_chat(PRIMARY))]
    assert events[-1].kind == "stream.end"
    [row] = ok.store.usage_logs
    assert (row.status, row.requested_target) == ("ok", PRIMARY)

    failing = _env(test_settings, PRIMARY, BACKUP)
    with pytest.raises(ModelUpstreamUnavailableError):
        _ = [ev async for ev in failing.svc.chat_stream(_chat())]
    [row] = failing.store.usage_logs
    assert (row.status, row.model_id) == ("error", BACKUP)
    _assert_attributed(row)


class FakeTtsGateway:
    """只实现语音合成流：先吐一个带轨迹的分片再按需抛错。"""

    telemetry = None

    def __init__(self, *, final: bool) -> None:
        self._final = final

    async def synthesize_stream(self, request: SpeechSynthesizeRequest) -> AsyncIterator[Any]:
        _ = request
        yield SpeechAudioChunk(audio_bytes=b"a", content_type="audio/mpeg", route_trace=TRACE)
        if self._final:
            yield SpeechAudioChunk(audio_bytes=b"", content_type="audio/mpeg", is_final=True)
        raise ModelUpstreamUnavailableError("断流")


@pytest.mark.parametrize(("final", "rows"), [(False, 1), (True, 0)])
async def test_tts_stream_records_until_final_chunk(final: bool, rows: int) -> None:
    store = InMemoryModelHubStore()
    metered = MeteredGateway(FakeTtsGateway(final=final), store)
    request = SpeechSynthesizeRequest(model_or_route="@tts", text="你好", attribution=ATTR)

    with pytest.raises(ModelUpstreamUnavailableError):
        _ = [chunk async for chunk in metered.synthesize_stream(request)]

    assert len(store.usage_logs) == rows
    if rows:
        assert (store.usage_logs[0].category, store.usage_logs[0].model_id) == (
            "speech_tts",
            BACKUP,
        )


# ---------------------------------------------------------------- 探针与查询向量缓存


async def test_embedding_probe_records_connectivity_row(test_settings: Settings) -> None:
    env = _env(test_settings)

    dims, _, cred_id, _ = await env.gateway.probe_embedding_model(EMBED)

    assert (dims, cred_id) == (DIMS, "c1")
    [row] = env.store.usage_logs
    assert (row.category, row.purpose, row.requested_target) == (
        "embedding",
        "connectivity_test",
        EMBED,
    )
    assert row.input_tokens == EMBED_TOKENS


async def test_pin_credential_reaches_probe_and_chat(test_settings: Settings) -> None:
    env = _env(test_settings)

    with pin_credential("c2"):
        _, _, cred_id, _ = await env.gateway.probe_embedding_model(EMBED)
        resp = await env.gateway.chat(_chat(PRIMARY))

    assert (cred_id, resp.route_trace.credential_id) == ("c2", "c2")
    assert {auth for _, auth in env.upstream.seen} == {"Bearer sk-c2"}
    await env.gateway.chat(_chat(PRIMARY))
    assert env.upstream.seen[-1][1] == "Bearer sk-c1"


async def test_query_cache_partial_hits_are_counted_full_hits_skip_row(
    test_settings: Settings,
) -> None:
    env = _env(test_settings, cache=CacheClient(FakeAsyncCacheRedis()))

    def _query(*texts: str) -> EmbedRequest:
        return EmbedRequest(
            space_id=SPACE_ID, texts=texts, input_kind=EmbedInputKind.QUERY, attribution=ATTR
        )

    await env.svc.embed(_query("a"))
    await env.svc.embed(_query("a", "b"))
    resp = await env.svc.embed(_query("a", "b"))

    assert resp.cache_hits == len(resp.vectors)
    first, second = env.store.usage_logs
    assert first.usage_metrics == {}
    assert second.usage_metrics == {"cache_hits": 1.0}
