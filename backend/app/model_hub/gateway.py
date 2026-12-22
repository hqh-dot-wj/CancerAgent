"""企业级全类型大模型统一网关编排器（依托 ResilientExecutionEngine 承载全部 8 类任务管道）。"""

from __future__ import annotations

import base64
import dataclasses
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from app.core.cache import CacheClient
from app.core.crypto import EnvelopeCipher
from app.core.http_client import HttpClientPool
from app.core.http_safety import HostResolver, IPNetwork
from app.core.redis import TokenBucketLimiter
from app.core.telemetry import TelemetryManager
from app.core.utils import gather_bounded, sha256_hex
from app.core.utils.json_util import loads
from app.model_hub.adapters import (
    DriverRegistry,
    OAuth2TokenCache,
    RawAudioChunk,
    RawChatResult,
    RawMediaOutputItem,
    UpstreamConnection,
    default_driver_registry,
    default_oauth2_token_cache,
)
from app.model_hub.adapters.base import (
    build_auth_headers,
    classify_upstream_http_error,
    map_client_exception,
)
from app.model_hub.catalog import (
    calculate_cost_cny,
    estimate_messages_tokens,
    estimate_text_tokens,
    extract_clean_json_text,
    sanitize_chat_request_for_target,
)
from app.model_hub.domain import (
    AsyncJobStatus,
    AttributionContext,
    BillingUnit,
    CanonicalMessage,
    ChatRequest,
    ChatResponse,
    ChatStreamEvent,
    DocumentParseRequest,
    DocumentParseResponse,
    EmbeddingDimensionMismatchError,
    EmbedInputKind,
    EmbedRequest,
    EmbedResponse,
    HostingType,
    MediaJobHandle,
    MediaJobSubmitRequest,
    ModelCatalogStore,
    ModelCategory,
    ModelGatewayError,
    ModelUpstreamUnavailableError,
    ModerationRequest,
    ModerationResponse,
    ProtocolKind,
    RealtimeSessionRequest,
    RealtimeSessionTicket,
    RerankRequest,
    RerankResponse,
    RouteDecisionTrace,
    SovereigntyViolationError,
    SpeechAudioChunk,
    SpeechSynthesizeRequest,
    SpeechSynthesizeResponse,
    SpeechTranscribeRequest,
    SpeechTranscribeResponse,
    StoredMediaArtifact,
    TextPart,
    ThinkingPart,
    TokenUsage,
    UsagePurpose,
)
from app.model_hub.domain.snapshots import EndpointSnapshot, ProviderSnapshot, ResolvedCandidate
from app.model_hub.execution import ResilientExecutionEngine, UnaryExecutionOutcome
from app.model_hub.media import (
    ObjectBytesFetcher,
    ObjectStorageWriter,
    inline_internal_images,
    persist_from_base64_or_temp_url,
)
from app.model_hub.routing import (
    CredentialPoolManager,
    ModelRoutingPlanner,
    SelfHostedClusterManager,
)
from app.model_hub.routing.policy import ensure_enabled_target

_PINNED_CREDENTIAL: ContextVar[str | None] = ContextVar("model_hub_pinned_credential", default=None)
_PROBE_TEXT = "ping"


@contextmanager
def pin_credential(credential_id: str) -> Iterator[None]:
    """凭据单测用：块内的单次调用指定这把凭据，冷却中、失效的也直接用它（同 execute_unary）。

    和 pin_channel 一起用才只走这一条渠道。流式（语音合成）的执行内核不支持指定凭据，
    块内照常选 Key。
    """
    token = _PINNED_CREDENTIAL.set(credential_id)
    try:
        yield
    finally:
        _PINNED_CREDENTIAL.reset(token)


class ModelGateway:
    """全类型大模型统一网关（覆盖对话/Responses/向量/重排/审核/语音/OCR/异步媒体/实时会话）。"""

    def __init__(
        self,
        *,
        store: ModelCatalogStore,
        cipher: EnvelopeCipher,
        limiter: TokenBucketLimiter | None = None,
        cache: CacheClient | None = None,
        storage_fetcher: ObjectBytesFetcher | None = None,
        storage_writer: ObjectStorageWriter | None = None,
        telemetry: TelemetryManager | None = None,
        drivers: DriverRegistry = default_driver_registry,
        key_pool: CredentialPoolManager | None = None,
        self_hosted: SelfHostedClusterManager | None = None,
        oauth_cache: OAuth2TokenCache = default_oauth2_token_cache,
        host_resolver: HostResolver | None = None,
        transport_override: httpx.AsyncBaseTransport | None = None,
        http_client_pool: HttpClientPool | None = None,
        allowed_cidrs: Sequence[IPNetwork] | None = None,
        require_explicit_cidr: bool = False,
    ) -> None:
        self._store = store
        self._cache = cache
        self._storage_fetcher = storage_fetcher
        self._storage_writer: ObjectStorageWriter | None = storage_writer or (
            storage_fetcher  # type: ignore[assignment]
            if storage_fetcher is not None and hasattr(storage_fetcher, "put_bytes")
            else None
        )
        self._drivers = drivers
        self._planner = ModelRoutingPlanner(store)
        self._engine = ResilientExecutionEngine(
            store=store,
            cipher=cipher,
            limiter=limiter,
            telemetry=telemetry,
            key_pool=key_pool,
            self_hosted=self_hosted,
            oauth_cache=oauth_cache,
            host_resolver=host_resolver,
            transport_override=transport_override,
            http_client_pool=http_client_pool,
            allowed_cidrs=allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
        )

    @property
    def telemetry(self) -> TelemetryManager | None:
        """失败计量（usage_recorder）和成功行用同一组 Prometheus 指标。"""
        return self._engine.telemetry

    @staticmethod
    def _finalize_chat_usage(
        raw_usage: TokenUsage,
        *,
        est_input: int,
        parts: Sequence[Any],
    ) -> TokenUsage:
        if not raw_usage.estimated and raw_usage.total_tokens > 0:
            return raw_usage
        out_text = "".join(p.text for p in parts if isinstance(p, TextPart))
        think_text = "".join(p.text for p in parts if isinstance(p, ThinkingPart))
        return TokenUsage(
            input_tokens=est_input,
            output_tokens=estimate_text_tokens(out_text),
            reasoning_tokens=estimate_text_tokens(think_text),
            estimated=True,
        )

    @staticmethod
    def _affinity_key(agent_id: str | None, conversation_id: str | None) -> str:
        return f"{agent_id or ''}:{conversation_id or ''}"

    async def _run_category_unary[RawT, RespT](
        self,
        *,
        category: ModelCategory,
        span_name: str,
        target: str,
        explicit_fallbacks: Sequence[str],
        attribution: AttributionContext,
        invoke_fn: Callable[[ResolvedCandidate, UpstreamConnection], Awaitable[RawT]],
        extract_usage: Callable[[RawT], TokenUsage],
        build_response: Callable[[UnaryExecutionOutcome[RawT], TokenUsage, float], RespT],
        resolve_default_protocol: Callable[[ProviderSnapshot], ProtocolKind | None] | None = None,
        resolve_trace_url: Callable[[ProviderSnapshot, EndpointSnapshot], str] | None = None,
        idempotent: bool = True,
    ) -> RespT:
        """统一承载非对话单次管道的路由建计划、韧性执行、用量核算与结果组装。"""
        plan = await self._planner.build_category_plan(
            category=category,
            target=target,
            explicit_fallbacks=explicit_fallbacks,
            max_data_residency=attribution.max_data_residency,
        )
        outcome = await self._engine.execute_unary(
            plan=plan,
            requested_target=target,
            invoke_fn=invoke_fn,
            resolve_default_protocol=resolve_default_protocol,
            resolve_trace_url=resolve_trace_url,
            affinity_key=self._affinity_key(attribution.agent_id, attribution.conversation_id),
            idempotent=idempotent,
            preferred_credential_id=_PINNED_CREDENTIAL.get(),
        )
        usage = extract_usage(outcome.raw)
        cost = await self._engine.record_usage_and_span(
            span_name=span_name,
            requested_target=target,
            candidate=outcome.candidate,
            credential_id=outcome.route_trace.credential_id,
            category=category,
            usage=usage,
            latency_ms=outcome.latency_ms,
            ttft_ms=None,
            transition=outcome.route_trace.transition,
            reason=outcome.route_trace.reason,
            attribution=attribution,
        )
        return build_response(outcome, usage, cost)

    # --- 1. 对话与推理管道（兼容 Chat Completions / Responses API / Azure / Claude / Gemini） ---

    async def chat(self, request: ChatRequest) -> ChatResponse:
        prepared = await inline_internal_images(request, self._storage_fetcher)
        est_input = estimate_messages_tokens(prepared.messages, prepared.tools)
        plan = await self._planner.build_chat_plan(
            target=prepared.model_or_route,
            estimated_input_tokens=est_input,
            required_capabilities=prepared.required_capabilities(),
            explicit_fallbacks=prepared.fallback_models,
            max_data_residency=prepared.attribution.max_data_residency,
            prefer_tier=prepared.attribution.prefer_tier,
            budget_soft_exceeded=prepared.attribution.budget_soft_exceeded,
        )

        async def _invoke_chat(
            cand: ResolvedCandidate,
            conn: UpstreamConnection,
        ) -> tuple[RawChatResult, bool]:
            sanitized = sanitize_chat_request_for_target(
                prepared,
                capabilities=set(cand.model.capabilities),
                protocol=conn.protocol,
                dialect=cand.provider.dialect,
                default_params=cand.model.default_params,
            )
            need_json_cleanup = (
                prepared.response_format.kind == "json_schema"
                and sanitized.response_format.kind != "json_schema"
            )
            driver = self._drivers.get_chat_driver(conn.protocol)
            raw = await driver.complete(conn, sanitized)
            return raw, need_json_cleanup

        outcome = await self._engine.execute_unary(
            plan=plan,
            requested_target=request.model_or_route,
            invoke_fn=_invoke_chat,
            affinity_key=self._affinity_key(
                prepared.attribution.agent_id,
                prepared.attribution.conversation_id,
            ),
            allow_context_window_upgrade=True,
            preferred_credential_id=_PINNED_CREDENTIAL.get(),
        )
        raw_res, need_cleanup = outcome.raw
        parts = list(raw_res.parts)
        if need_cleanup:
            parts = [
                TextPart(extract_clean_json_text(p.text)) if isinstance(p, TextPart) else p
                for p in parts
            ]

        usage = self._finalize_chat_usage(raw_res.usage, est_input=est_input, parts=parts)
        cost = await self._engine.record_usage_and_span(
            span_name="model_hub.chat",
            requested_target=request.model_or_route,
            candidate=outcome.candidate,
            credential_id=outcome.credential.id if outcome.credential else None,
            category=ModelCategory.LLM,
            usage=usage,
            latency_ms=outcome.latency_ms,
            ttft_ms=raw_res.ttft_ms,
            transition=outcome.route_trace.transition,
            reason=outcome.route_trace.reason,
            attribution=request.attribution,
        )
        return ChatResponse(
            message=CanonicalMessage(role="assistant", parts=tuple(parts)),
            finish_reason=raw_res.finish_reason,
            usage=usage,
            cost_cny=cost,
            latency_ms=outcome.latency_ms,
            ttft_ms=raw_res.ttft_ms,
            route_trace=outcome.route_trace,
            upstream_response_id=raw_res.upstream_response_id,
        )

    async def chat_stream(self, request: ChatRequest) -> AsyncGenerator[ChatStreamEvent]:
        prepared = await inline_internal_images(request, self._storage_fetcher)
        est_input = estimate_messages_tokens(prepared.messages, prepared.tools)
        plan = await self._planner.build_chat_plan(
            target=prepared.model_or_route,
            estimated_input_tokens=est_input,
            required_capabilities=prepared.required_capabilities(),
            explicit_fallbacks=prepared.fallback_models,
            max_data_residency=prepared.attribution.max_data_residency,
            prefer_tier=prepared.attribution.prefer_tier,
            budget_soft_exceeded=prepared.attribution.budget_soft_exceeded,
        )

        def _open_chat_stream(
            cand: ResolvedCandidate,
            conn: UpstreamConnection,
        ) -> AsyncIterator[ChatStreamEvent | RawChatResult]:
            sanitized = sanitize_chat_request_for_target(
                prepared,
                capabilities=set(cand.model.capabilities),
                protocol=conn.protocol,
                dialect=cand.provider.dialect,
                default_params=cand.model.default_params,
            )
            driver = self._drivers.get_chat_driver(conn.protocol)
            return driver.stream(conn, sanitized)

        emitted_start = False
        async for item, cand, cred, route_trace, started in self._engine.execute_guarded_stream(
            plan=plan,
            requested_target=request.model_or_route,
            open_stream_fn=_open_chat_stream,
            is_payload_item=lambda x: isinstance(x, ChatStreamEvent),
            affinity_key=self._affinity_key(
                prepared.attribution.agent_id,
                prepared.attribution.conversation_id,
            ),
        ):
            if isinstance(item, ChatStreamEvent):
                if not emitted_start:
                    emitted_start = True
                    yield ChatStreamEvent(kind="stream.start", route_trace=route_trace)
                yield item
            elif isinstance(item, RawChatResult):
                if not emitted_start:
                    yield ChatStreamEvent(kind="stream.start", route_trace=route_trace)
                usage = self._finalize_chat_usage(item.usage, est_input=est_input, parts=item.parts)
                latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
                cost = await self._engine.record_usage_and_span(
                    span_name="model_hub.chat_stream",
                    requested_target=request.model_or_route,
                    candidate=cand,
                    credential_id=cred.id if cred else None,
                    category=ModelCategory.LLM,
                    usage=usage,
                    latency_ms=latency_ms,
                    ttft_ms=item.ttft_ms,
                    transition=route_trace.transition,
                    reason=route_trace.reason,
                    attribution=request.attribution,
                )
                final_resp = ChatResponse(
                    message=CanonicalMessage(role="assistant", parts=item.parts),
                    finish_reason=item.finish_reason,
                    usage=usage,
                    cost_cny=cost,
                    latency_ms=latency_ms,
                    ttft_ms=item.ttft_ms,
                    route_trace=route_trace,
                    upstream_response_id=item.upstream_response_id,
                )
                yield ChatStreamEvent(kind="stream.end", response=final_resp)
                return

    # --- 2. 向量化管道（不可变向量空间、Query 缓存、统一执行内核批调用与维度强校验） ---

    async def embed(self, request: EmbedRequest) -> EmbedResponse:
        started = time.perf_counter()
        space = await self._store.get_embedding_space(request.space_id)
        if space is None:
            raise ModelGatewayError(
                status_code=404,
                code="EMBEDDING_SPACE_NOT_FOUND",
                title="向量空间不存在",
                detail=f"找不到向量空间 space_id={request.space_id}",
            )
        model = await self._store.get_model(space.model_id)
        if model is None:
            raise ModelGatewayError(
                status_code=404,
                code="EMBEDDING_MODEL_NOT_FOUND",
                title="向量空间绑定的模型不存在",
            )
        provider = await self._store.get_provider(model.provider_id)
        eff_proto = model.resolve_protocol(provider.embed_protocol if provider else None)
        if provider is None or eff_proto is None:
            raise ModelGatewayError(
                status_code=400,
                code="EMBEDDING_PROVIDER_UNAVAILABLE",
                title="向量供应商不可用或不支持向量化",
            )
        # 停用要立即生效，查询向量缓存也不再命中
        ensure_enabled_target(model, provider)
        if not request.attribution.max_data_residency.allows_target(provider.data_residency):
            residency = request.attribution.max_data_residency
            raise SovereigntyViolationError(
                f"向量模型 {model.display_name} 违反数据驻留边界 {residency}"
            )

        results: list[tuple[float, ...] | None] = [None] * len(request.texts)
        missing_indices: list[int] = []
        cache_hits = 0

        if request.input_kind == EmbedInputKind.QUERY and self._cache is not None:
            for idx, text in enumerate(request.texts):
                ckey = f"embed:q:{space.id}:{sha256_hex(text)}"
                cached_vec = await self._cache.get(ckey)
                if isinstance(cached_vec, list) and len(cached_vec) == space.dims:
                    results[idx] = tuple(float(v) for v in cached_vec)
                    cache_hits += 1
                else:
                    missing_indices.append(idx)
        else:
            missing_indices = list(range(len(request.texts)))

        total_in_tokens = 0
        cred_used: str | None = None

        if missing_indices:
            batch_size = max(1, provider.embed_batch_limit)
            batches: list[list[int]] = [
                missing_indices[i : i + batch_size]
                for i in range(0, len(missing_indices), batch_size)
            ]
            driver = self._drivers.get_embed_driver(eff_proto)
            locked_plan = (ResolvedCandidate(model=model, provider=provider),)

            async def _embed_batch(
                idx_batch: list[int],
            ) -> tuple[list[int], tuple[tuple[float, ...], ...], int, str | None]:
                batch_texts = [request.texts[i] for i in idx_batch]

                async def _invoke_embed(
                    _cand: ResolvedCandidate,
                    conn: UpstreamConnection,
                ) -> tuple[tuple[tuple[float, ...], ...], TokenUsage]:
                    raw = await driver.embed(
                        conn,
                        batch_texts,
                        dims=space.dims,
                        input_kind=request.input_kind,
                    )
                    for vec in raw.vectors:
                        if len(vec) != space.dims:
                            raise EmbeddingDimensionMismatchError(
                                expected=space.dims,
                                actual=len(vec),
                                model_name=model.model_name,
                            )
                    return raw.vectors, raw.usage

                outcome = await self._engine.execute_unary(
                    plan=locked_plan,
                    requested_target=f"space:{space.id}",
                    resolve_default_protocol=lambda p: p.embed_protocol,
                    invoke_fn=_invoke_embed,
                    affinity_key=self._affinity_key(
                        request.attribution.agent_id,
                        request.attribution.conversation_id,
                    ),
                )
                vectors, raw_usage = outcome.raw
                tok = (
                    raw_usage.input_tokens
                    if not raw_usage.estimated and raw_usage.input_tokens > 0
                    else sum(estimate_text_tokens(t) for t in batch_texts)
                )
                return idx_batch, vectors, tok, outcome.route_trace.credential_id

            batch_outputs = await gather_bounded(batches, _embed_batch, concurrency=4)
            for idx_batch, vecs, tok, cid in batch_outputs:
                total_in_tokens += tok
                cred_used = cid
                for pos, vec in zip(idx_batch, vecs, strict=True):
                    results[pos] = vec
                    if request.input_kind == EmbedInputKind.QUERY and self._cache is not None:
                        ckey = f"embed:q:{space.id}:{sha256_hex(request.texts[pos])}"
                        await self._cache.set(ckey, list(vec), ttl_seconds=3600)

        final_vectors = tuple(v for v in results if v is not None)
        # 部分命中缓存：这一行只算没命中的那些，命中数记进 usage_metrics；全部命中不调上游、不记行
        hit_metrics = {"cache_hits": float(cache_hits)} if cache_hits else {}
        usage = TokenUsage(input_tokens=total_in_tokens, extra_metrics=hit_metrics)
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)

        if missing_indices:
            cost = await self._engine.record_usage_and_span(
                span_name="model_hub.embed",
                requested_target=f"space:{space.id}",
                candidate=ResolvedCandidate(model=model, provider=provider),
                credential_id=cred_used,
                category=ModelCategory.EMBEDDING,
                usage=usage,
                latency_ms=latency_ms,
                ttft_ms=None,
                transition="direct",
                reason=None,
                attribution=request.attribution,
            )
        else:
            cost = calculate_cost_cny(usage, model.pricing)

        return EmbedResponse(
            space_id=space.id,
            dims=space.dims,
            vectors=final_vectors,
            usage=usage,
            cost_cny=cost,
            cache_hits=cache_hits,
            latency_ms=latency_ms,
        )

    async def probe_embedding_model(
        self,
        model_id: str,
        *,
        dims: int | None = None,
        attribution: AttributionContext | None = None,
    ) -> tuple[int, float, str | None, str]:
        """对单个向量模型发起最小连通性探针（无须预先创建 EmbeddingSpace）。

        dims 为 None 时不传维度，模型按原生维度返回，返回值里的维度就是它的真实维度。
        探针也是一次上游调用，照常记一行；不传归属时用途记为连通测试。
        """
        model = await self._store.get_model(model_id)
        if model is None:
            raise ModelGatewayError(
                status_code=404,
                code="EMBEDDING_MODEL_NOT_FOUND",
                title="向量模型不存在",
            )
        provider = await self._store.get_provider(model.provider_id)
        eff_proto = model.resolve_protocol(provider.embed_protocol if provider else None)
        if provider is None or eff_proto is None:
            raise ModelGatewayError(
                status_code=400,
                code="EMBEDDING_PROVIDER_UNAVAILABLE",
                title="供应商不支持向量化接口",
            )
        ensure_enabled_target(model, provider)
        driver = self._drivers.get_embed_driver(eff_proto)
        outcome = await self._engine.execute_unary(
            plan=[ResolvedCandidate(model=model, provider=provider)],
            requested_target=model_id,
            resolve_default_protocol=lambda p: p.embed_protocol,
            invoke_fn=lambda _c, conn: driver.embed(
                conn,
                (_PROBE_TEXT,),
                dims=dims,
                input_kind=EmbedInputKind.QUERY,
            ),
            preferred_credential_id=_PINNED_CREDENTIAL.get(),
        )
        await self._record_embed_probe(
            outcome,
            outcome.raw.usage,
            attribution or AttributionContext(purpose=UsagePurpose.CONNECTIVITY_TEST),
        )
        actual_dims = len(outcome.raw.vectors[0]) if outcome.raw.vectors else 0
        return (
            actual_dims,
            outcome.latency_ms,
            outcome.route_trace.credential_id,
            outcome.route_trace.endpoint_url,
        )

    async def _record_embed_probe(
        self,
        outcome: UnaryExecutionOutcome[Any],
        raw_usage: TokenUsage,
        attribution: AttributionContext,
    ) -> None:
        # 上游没报 Token 时按探针文本估算，并标为估算
        reported = not raw_usage.estimated and raw_usage.input_tokens > 0
        tokens = raw_usage.input_tokens if reported else estimate_text_tokens(_PROBE_TEXT)
        await self._engine.record_usage_and_span(
            span_name="model_hub.embed_probe",
            requested_target=outcome.route_trace.requested_target,
            candidate=outcome.candidate,
            credential_id=outcome.route_trace.credential_id,
            category=ModelCategory.EMBEDDING,
            usage=TokenUsage(input_tokens=tokens, estimated=not reported),
            latency_ms=outcome.latency_ms,
            ttft_ms=None,
            transition=outcome.route_trace.transition,
            reason=outcome.route_trace.reason,
            attribution=attribution,
        )

    # --- 3. 统一重排管道（Rerank） ---

    async def rerank(self, request: RerankRequest) -> RerankResponse:
        def _extract_rerank_usage(raw: Any) -> TokenUsage:
            in_tok = (
                raw.usage.input_tokens
                if not raw.usage.estimated and raw.usage.input_tokens > 0
                else estimate_text_tokens(request.query)
                + sum(estimate_text_tokens(d) for d in request.documents)
            )
            return TokenUsage(input_tokens=in_tok, estimated=raw.usage.estimated)

        return await self._run_category_unary(
            category=ModelCategory.RERANK,
            span_name="model_hub.rerank",
            target=request.model_or_route,
            explicit_fallbacks=request.fallback_models,
            attribution=request.attribution,
            resolve_default_protocol=lambda p: p.rerank_protocol,
            resolve_trace_url=lambda p, ep: p.rerank_url or ep.base_url,
            invoke_fn=lambda _c, conn: self._drivers.get_rerank_driver(conn.protocol).rerank(
                conn,
                request.query,
                request.documents,
                top_n=request.top_n,
            ),
            extract_usage=_extract_rerank_usage,
            build_response=lambda out, usage, cost: RerankResponse(
                items=out.raw.items,
                usage=usage,
                cost_cny=cost,
                latency_ms=out.latency_ms,
                route_trace=out.route_trace,
            ),
        )

    # --- 4. 内容安全审核护栏管道（Moderation） ---

    async def moderate(self, request: ModerationRequest) -> ModerationResponse:
        prepared = request
        if request.image_storage_key and not request.image_base64:
            if self._storage_fetcher is None:
                raise ModelGatewayError(
                    status_code=500,
                    code="STORAGE_FETCHER_UNAVAILABLE",
                    title="对象存储读取器未配置，无法内联审核图片",
                )
            img_bytes = await self._storage_fetcher.get_bytes(request.image_storage_key)
            prepared = dataclasses.replace(
                request,
                image_base64=base64.b64encode(img_bytes).decode("ascii"),
            )

        return await self._run_category_unary(
            category=ModelCategory.MODERATION,
            span_name="model_hub.moderate",
            target=prepared.model_or_route,
            explicit_fallbacks=prepared.fallback_models,
            attribution=prepared.attribution,
            invoke_fn=lambda _c, conn: self._drivers.get_moderation_driver(conn.protocol).moderate(
                conn,
                prepared,
            ),
            extract_usage=lambda raw: raw.usage,
            build_response=lambda out, usage, cost: ModerationResponse(
                flagged=out.raw.flagged,
                categories=out.raw.categories,
                category_scores=out.raw.category_scores,
                usage=usage,
                cost_cny=cost,
                latency_ms=out.latency_ms,
                route_trace=out.route_trace,
            ),
        )

    # --- 5. 语音识别（STT）与流式语音合成（TTS）二进制管道 ---

    async def transcribe(self, request: SpeechTranscribeRequest) -> SpeechTranscribeResponse:
        return await self._run_category_unary(
            category=ModelCategory.SPEECH_STT,
            span_name="model_hub.transcribe",
            target=request.model_or_route,
            explicit_fallbacks=request.fallback_models,
            attribution=request.attribution,
            invoke_fn=lambda _c, conn: self._drivers.get_stt_driver(conn.protocol).transcribe(
                conn,
                request,
            ),
            extract_usage=lambda raw: raw.usage,
            build_response=lambda out, usage, cost: SpeechTranscribeResponse(
                text=out.raw.text,
                duration_seconds=out.raw.duration_seconds,
                language=out.raw.language,
                segments=out.raw.segments,
                usage=usage,
                cost_cny=cost,
                latency_ms=out.latency_ms,
                route_trace=out.route_trace,
            ),
        )

    async def synthesize_stream(
        self,
        request: SpeechSynthesizeRequest,
    ) -> AsyncGenerator[SpeechAudioChunk]:
        plan = await self._planner.build_category_plan(
            category=ModelCategory.SPEECH_TTS,
            target=request.model_or_route,
            explicit_fallbacks=request.fallback_models,
            max_data_residency=request.attribution.max_data_residency,
        )

        def _open_tts(
            _cand: ResolvedCandidate,
            conn: UpstreamConnection,
        ) -> AsyncIterator[RawAudioChunk]:
            return self._drivers.get_tts_driver(conn.protocol).synthesize_stream(conn, request)

        first = True
        total_audio_bytes = 0
        last_ct = "audio/mpeg"
        final_cand: ResolvedCandidate | None = None
        final_cred_id: str | None = None
        final_trace: RouteDecisionTrace | None = None
        started_ts = time.perf_counter()

        async for chunk, cand, cred, route_trace, started in self._engine.execute_guarded_stream(
            plan=plan,
            requested_target=request.model_or_route,
            open_stream_fn=_open_tts,
        ):
            final_cand = cand
            final_cred_id = cred.id if cred else None
            final_trace = route_trace
            started_ts = started
            last_ct = chunk.content_type
            total_audio_bytes += len(chunk.audio_bytes)
            yield SpeechAudioChunk(
                audio_bytes=chunk.audio_bytes,
                content_type=chunk.content_type,
                route_trace=route_trace if first else None,
            )
            first = False

        if final_cand is not None and final_trace is not None:
            usage = TokenUsage(
                billing_unit=BillingUnit.CHARACTERS,
                unit_quantity=float(len(request.text)),
                extra_metrics={"audio_bytes": float(total_audio_bytes)},
            )
            latency_ms = round((time.perf_counter() - started_ts) * 1000.0, 2)
            await self._engine.record_usage_and_span(
                span_name="model_hub.synthesize_stream",
                requested_target=request.model_or_route,
                candidate=final_cand,
                credential_id=final_cred_id,
                category=ModelCategory.SPEECH_TTS,
                usage=usage,
                latency_ms=latency_ms,
                ttft_ms=None,
                transition=final_trace.transition,
                reason=final_trace.reason,
                attribution=request.attribution,
            )
            yield SpeechAudioChunk(
                audio_bytes=b"",
                content_type=last_ct,
                is_final=True,
                route_trace=final_trace,
            )

    async def synthesize(self, request: SpeechSynthesizeRequest) -> SpeechSynthesizeResponse:
        started = time.perf_counter()
        buf = bytearray()
        content_type = "audio/mpeg"
        trace_obj: RouteDecisionTrace | None = None

        async for chunk in self.synthesize_stream(request):
            if chunk.route_trace is not None:
                trace_obj = chunk.route_trace
            if chunk.audio_bytes:
                buf.extend(chunk.audio_bytes)
                content_type = chunk.content_type

        if trace_obj is None:
            raise ModelUpstreamUnavailableError("TTS 合成流未返回任何有效分片")

        model = await self._store.get_model(trace_obj.resolved_model_id)
        usage = TokenUsage(
            billing_unit=BillingUnit.CHARACTERS,
            unit_quantity=float(len(request.text)),
            extra_metrics={"audio_bytes": float(len(buf))},
        )
        cost = calculate_cost_cny(usage, model.pricing) if model is not None else 0.0
        return SpeechSynthesizeResponse(
            audio_bytes=bytes(buf),
            content_type=content_type,
            usage=usage,
            cost_cny=cost,
            latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
            route_trace=trace_obj,
        )

    # --- 6. 版面文档解析 / 视觉 OCR 管道（供知识库与对话附件解析直接复用） ---

    async def parse_document(self, request: DocumentParseRequest) -> DocumentParseResponse:
        return await self._run_category_unary(
            category=ModelCategory.OCR_DOC,
            span_name="model_hub.parse_document",
            target=request.model_or_route,
            explicit_fallbacks=request.fallback_models,
            attribution=request.attribution,
            invoke_fn=lambda _c, conn: self._drivers.get_doc_parse_driver(
                conn.protocol
            ).parse_document(conn, request),
            extract_usage=lambda raw: raw.usage,
            build_response=lambda out, usage, cost: DocumentParseResponse(
                markdown=out.raw.markdown,
                page_count=out.raw.page_count,
                pages=out.raw.pages,
                extracted_images=out.raw.extracted_images,
                usage=usage,
                cost_cny=cost,
                latency_ms=out.latency_ms,
                route_trace=out.route_trace,
            ),
        )

    # --- 7. 异步/同步统一媒体生成作业管道（自动将临时 URL / Base64 转存本平台自有对象存储） ---

    async def _persist_media_items(
        self,
        items: Sequence[RawMediaOutputItem],
        *,
        proxy_url: str | None,
        allow_private: bool = False,
    ) -> tuple[StoredMediaArtifact, ...]:
        persisted: list[StoredMediaArtifact] = []
        for item in items:
            art = await persist_from_base64_or_temp_url(
                storage=self._storage_writer,
                b64_data=item.b64_data,
                temp_url=item.temp_url,
                default_mime_type=item.mime_type,
                proxy_url=proxy_url,
                allow_private=allow_private,
                allowed_cidrs=self._engine.allowed_cidrs,
                require_explicit_cidr=self._engine.require_explicit_cidr,
                resolver=self._engine.host_resolver,
                transport=self._engine.transport_override,
            )
            persisted.append(art)
        return tuple(persisted)

    async def submit_media_job(self, request: MediaJobSubmitRequest) -> MediaJobHandle:
        plan = await self._planner.build_category_plan(
            category=ModelCategory.IMAGE_GEN,
            target=request.model_or_route,
            explicit_fallbacks=request.fallback_models,
            max_data_residency=request.attribution.max_data_residency,
        )
        # 生图作业提交为非幂等操作：仅在确定未送达时允许切 Key/降级，超时绝不重复提交
        outcome = await self._engine.execute_unary(
            plan=plan,
            requested_target=request.model_or_route,
            invoke_fn=lambda _c, conn: self._drivers.get_media_job_driver(conn.protocol).submit(
                conn,
                request,
            ),
            idempotent=False,
        )
        raw_state = outcome.raw
        artifacts: tuple[StoredMediaArtifact, ...] = ()
        cost = 0.0

        if raw_state.status == AsyncJobStatus.SUCCEEDED:
            artifacts = await self._persist_media_items(
                raw_state.items,
                proxy_url=outcome.candidate.provider.proxy_url,
                allow_private=outcome.candidate.provider.hosting_type == HostingType.SELF_HOSTED,
            )
            cost = await self._engine.record_usage_and_span(
                span_name="model_hub.media_job.complete",
                requested_target=request.model_or_route,
                candidate=outcome.candidate,
                credential_id=outcome.route_trace.credential_id,
                category=ModelCategory.IMAGE_GEN,
                usage=raw_state.usage,
                latency_ms=outcome.latency_ms,
                ttft_ms=None,
                transition=outcome.route_trace.transition,
                reason=outcome.route_trace.reason,
                attribution=request.attribution,
            )

        return MediaJobHandle(
            provider_id=outcome.candidate.provider.id,
            model_id=outcome.candidate.model.id,
            model_name=outcome.candidate.model.model_name,
            protocol=outcome.protocol,
            credential_id=outcome.route_trace.credential_id,
            endpoint_url=outcome.route_trace.endpoint_url,
            status=raw_state.status,
            upstream_job_id=raw_state.upstream_job_id,
            artifacts=artifacts,
            error_detail=raw_state.error_detail,
            usage=raw_state.usage,
            cost_cny=cost,
            latency_ms=outcome.latency_ms,
            route_trace=outcome.route_trace,
            attribution=request.attribution,
        )

    async def poll_media_job(self, handle: MediaJobHandle) -> MediaJobHandle:
        """轮询异步媒体生成任务（纳管至执行内核限流/槽位/冷却）；成功后转存媒体入平台对象存储。"""
        if handle.status in {AsyncJobStatus.SUCCEEDED, AsyncJobStatus.FAILED}:
            return handle
        if not handle.upstream_job_id:
            raise ModelGatewayError(
                status_code=400,
                code="MEDIA_JOB_ID_MISSING",
                title="媒体作业句柄缺少 upstream_job_id，无法轮询",
            )

        model = await self._store.get_model(handle.model_id)
        provider = await self._store.get_provider(handle.provider_id)
        if model is None or provider is None:
            raise ModelGatewayError(
                status_code=404,
                code="MEDIA_JOB_MODEL_OR_PROVIDER_GONE",
                title="异步作业关联的模型或供应商已被移除",
            )

        driver = self._drivers.get_media_job_driver(handle.protocol)
        job_id = handle.upstream_job_id
        outcome = await self._engine.execute_unary(
            plan=[ResolvedCandidate(model=model, provider=provider)],
            requested_target=handle.model_id,
            resolve_default_protocol=lambda _p: handle.protocol,
            preferred_credential_id=handle.credential_id,
            invoke_fn=lambda _c, conn: driver.poll(conn, job_id),
        )
        raw_state = outcome.raw

        artifacts: tuple[StoredMediaArtifact, ...] = ()
        cost = 0.0
        if raw_state.status == AsyncJobStatus.SUCCEEDED:
            artifacts = await self._persist_media_items(
                raw_state.items,
                proxy_url=provider.proxy_url,
                allow_private=provider.hosting_type == HostingType.SELF_HOSTED,
            )
            # 记提交时调用方请求的目标（可能是别名），句柄里只有解析后的模型
            target = handle.route_trace.requested_target if handle.route_trace else handle.model_id
            cost = await self._engine.record_usage_and_span(
                span_name="model_hub.media_job.poll_complete",
                requested_target=target,
                candidate=outcome.candidate,
                credential_id=outcome.route_trace.credential_id,
                category=ModelCategory.IMAGE_GEN,
                usage=raw_state.usage,
                latency_ms=outcome.latency_ms,
                ttft_ms=None,
                transition=handle.route_trace.transition if handle.route_trace else "direct",
                reason=handle.route_trace.reason if handle.route_trace else None,
                attribution=handle.attribution,
            )

        return dataclasses.replace(
            handle,
            status=raw_state.status,
            artifacts=artifacts,
            error_detail=raw_state.error_detail,
            usage=raw_state.usage,
            cost_cny=cost,
            latency_ms=outcome.latency_ms,
        )

    # --- 8. 全双工实时语音/多模态双向流会话票据签发端口（WebSocket Realtime API） ---

    async def issue_realtime_ticket(
        self,
        request: RealtimeSessionRequest,
    ) -> RealtimeSessionTicket:
        """为实时全双工语音对话校验主权并经执行内核签发连接票据（默认仅限短期临时令牌）。"""
        plan = await self._planner.build_chat_plan(
            target=request.model_or_route,
            estimated_input_tokens=64,
            required_capabilities=set(),
            explicit_fallbacks=(),
            max_data_residency=request.attribution.max_data_residency,
        )

        async def _issue_with_conn(
            cand: ResolvedCandidate,
            conn: UpstreamConnection,
        ) -> tuple[str, dict[str, str], int, bool]:
            model, provider = cand.model, cand.provider
            parsed = urlparse(conn.base_url.rstrip("/"))
            ws_scheme = "wss" if parsed.scheme == "https" else "ws"
            base_ws = f"{ws_scheme}://{parsed.netloc}{parsed.path}"

            if conn.protocol == ProtocolKind.GEMINI_NATIVE:
                ws_url = (
                    f"{ws_scheme}://{parsed.netloc}/ws/"
                    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
                )
            else:
                ws_url = f"{base_ws}/realtime?model={quote(model.model_name, safe='-_.:')}"

            if request.delivery_mode == "server_proxy":
                headers = build_auth_headers(conn)
                if conn.protocol in {ProtocolKind.OPENAI_COMPAT, ProtocolKind.OPENAI_RESPONSES}:
                    headers.setdefault("OpenAI-Beta", "realtime=v1")
                dyn = await conn.prepare_dynamic_headers("GET", conn.base_url)
                headers.update(dyn)
                return ws_url, headers, int(time.time()) + 300, False

            # client_ephemeral：严禁外泄长期 Key，须向支持临时密钥的供应商申请 client_secret
            if conn.protocol not in {ProtocolKind.OPENAI_COMPAT, ProtocolKind.OPENAI_RESPONSES}:
                raise ModelGatewayError(
                    status_code=501,
                    code="REALTIME_EPHEMERAL_TOKEN_UNSUPPORTED",
                    title="上游供应商协议不支持签发临时实时会话密钥",
                    detail=(
                        f"协议 {conn.protocol.value} 暂不支持临时客户端令牌，"
                        "为防止长期密钥泄露，请改用 server_proxy 服务端代连模式"
                    ),
                )

            payload: dict[str, Any] = {
                "model": model.model_name,
                "voice": request.voice,
                "modalities": list(request.modalities),
            }
            if request.instructions:
                payload["instructions"] = request.instructions

            async with conn.create_http_client() as client:
                dyn = await conn.prepare_dynamic_headers(
                    "POST", "/realtime/sessions", json_body=payload
                )
                try:
                    resp = await client.request(
                        "POST", "/realtime/sessions", headers=dyn, json_body=payload
                    )
                except Exception as exc:
                    raise map_client_exception(exc) from exc

            if resp.status_code >= 400:
                if resp.status_code in {404, 405, 501}:
                    raise ModelGatewayError(
                        status_code=501,
                        code="REALTIME_EPHEMERAL_TOKEN_UNSUPPORTED",
                        title="上游供应商未提供临时实时会话密钥接口",
                        detail="为防止长期 API Key 泄露，请升级供应商配置或使用 server_proxy 模式",
                    )
                raise classify_upstream_http_error(
                    resp.status_code,
                    resp.content,
                    retry_after_header=resp.headers.get("retry-after"),
                )

            data = loads(resp.content)
            secret_obj = data.get("client_secret") if isinstance(data, dict) else None
            if not isinstance(secret_obj, dict):
                raise ModelGatewayError(
                    status_code=502,
                    code="REALTIME_EPHEMERAL_TOKEN_MISSING",
                    title="上游未返回有效的临时实时会话令牌",
                    detail="响应中缺少 client_secret 对象，拒绝签发长期密钥",
                )
            eph_val = str(secret_obj.get("value") or "").strip()
            if not eph_val:
                raise ModelGatewayError(
                    status_code=502,
                    code="REALTIME_EPHEMERAL_TOKEN_MISSING",
                    title="上游未返回有效的临时实时会话令牌",
                    detail="响应中缺少 client_secret.value，拒绝签发长期密钥",
                )
            exp_epoch = int(secret_obj.get("expires_at") or (int(time.time()) + 60))
            _ = provider
            return (
                ws_url,
                {"Authorization": f"Bearer {eph_val}", "OpenAI-Beta": "realtime=v1"},
                exp_epoch,
                True,
            )

        outcome = await self._engine.execute_unary(
            plan=plan,
            requested_target=request.model_or_route,
            invoke_fn=_issue_with_conn,
            affinity_key=self._affinity_key(
                request.attribution.agent_id,
                request.attribution.conversation_id,
            ),
            idempotent=False,
        )
        ws_url, headers, expires_at, is_ephemeral = outcome.raw
        return RealtimeSessionTicket(
            ws_url=ws_url,
            protocol=outcome.protocol,
            model_name=outcome.candidate.model.model_name,
            headers=headers,
            expires_at_epoch=expires_at,
            route_trace=outcome.route_trace,
            is_ephemeral=is_ephemeral,
        )
