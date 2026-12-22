"""通用韧性执行内核（ResilientExecutionEngine）。

将“四层容灾、模型级协议覆盖、自建槽位溢出、多 Key 秒切、本地限流、OTel 埋点与多维计费落库”
与具体 API 形态解耦，使 Chat / Responses / Rerank / Moderation / STT / TTS / OCR / MediaJob
全部零重复共享同一套高可用基础设施内核。
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

import httpx
from opentelemetry import trace

from app.core.crypto import EnvelopeCipher
from app.core.http_client import HttpClientPool
from app.core.http_safety import HostResolver, IPNetwork
from app.core.redis import TokenBucketLimiter
from app.core.telemetry import LlmCallMetric, TelemetryManager, build_genai_span_attributes
from app.core.utils import loads
from app.model_hub.adapters import (
    OAuth2TokenCache,
    UpstreamConnection,
    default_oauth2_token_cache,
    enforce_ttft_and_idle_timeout,
)
from app.model_hub.catalog import calculate_cost_cny
from app.model_hub.domain import (
    AttributionContext,
    ContextLengthExceededError,
    CredentialStatus,
    HostingType,
    ModelCatalogStore,
    ModelCategory,
    ModelGatewayError,
    ModelUpstreamUnavailableError,
    ProtocolKind,
    RouteDecisionTrace,
    TokenUsage,
    UsageLogRecord,
)
from app.model_hub.domain.exceptions import FailedAttempt, LocalRateLimitedError
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    EndpointSnapshot,
    ModelSnapshot,
    ProviderSnapshot,
    ResolvedCandidate,
)
from app.model_hub.routing import (
    CredentialPoolManager,
    SelfHostedClusterManager,
    extract_self_hosted_allowed_hosts,
)
from app.model_hub.routing.key_pool import scoped_model_id

tracer = trace.get_tracer("app.model_hub")
logger = logging.getLogger("app.model_hub.execution")

TransitionKind = Literal["direct", "upgraded", "degraded", "key_failover", "endpoint_failover"]

_MIN_DEFAULT_BURST = 5
_DEFAULT_BURST_DIVISOR = 6
_SECONDS_PER_MINUTE = 60.0
# 快照里是这些状态时调用成功不复位：enabled 不用写库；disabled 是管理员停的，不能自动启用
_NO_RESET_STATUSES = frozenset({CredentialStatus.ENABLED, CredentialStatus.DISABLED})
_PINNED_MODEL: ContextVar[str | None] = ContextVar("model_hub_pinned_model", default=None)


@contextmanager
def pin_channel(model_id: str) -> Iterator[None]:
    """连通测试用：块内的调用只走这个模型自己这条渠道（本供应商下的这个模型）。

    规划器照常编排，执行内核把同名的其他渠道、备用链、升降级目标都去掉，
    这样探针成功就说明被测的这条渠道本身是通的，不会被别的渠道兜底成假成功。
    """
    token = _PINNED_MODEL.set(model_id)
    try:
        yield
    finally:
        _PINNED_MODEL.reset(token)


def _pinned(plan: Sequence[ResolvedCandidate]) -> Sequence[ResolvedCandidate]:
    model_id = _PINNED_MODEL.get()
    if model_id is None:
        return plan
    return [cand for cand in plan if cand.model.id == model_id]


@dataclass(frozen=True, slots=True)
class UnaryExecutionOutcome[T]:
    """通用单次执行成功后的封装产物（附带完整路由决策轨迹与耗时）。"""

    raw: T
    candidate: ResolvedCandidate
    credential: CredentialSnapshot | None
    endpoint: EndpointSnapshot
    protocol: ProtocolKind
    route_trace: RouteDecisionTrace
    latency_ms: float


class ResilientExecutionEngine:
    """跨 API 管道复用的统一韧性执行与计量引擎。"""

    def __init__(
        self,
        *,
        store: ModelCatalogStore,
        cipher: EnvelopeCipher,
        limiter: TokenBucketLimiter | None = None,
        telemetry: TelemetryManager | None = None,
        key_pool: CredentialPoolManager | None = None,
        self_hosted: SelfHostedClusterManager | None = None,
        oauth_cache: OAuth2TokenCache = default_oauth2_token_cache,
        host_resolver: HostResolver | None = None,
        transport_override: httpx.AsyncBaseTransport | None = None,
        http_client_pool: HttpClientPool | None = None,
        allowed_cidrs: Sequence[IPNetwork] | None = None,
        require_explicit_cidr: bool = False,
    ) -> None:
        self.store = store
        self.cipher = cipher
        self.limiter = limiter
        self.telemetry = telemetry
        self.key_pool = key_pool or CredentialPoolManager()
        self.self_hosted = self_hosted or SelfHostedClusterManager()
        self.oauth_cache = oauth_cache
        self.host_resolver = host_resolver
        self.transport_override = transport_override
        self.http_client_pool = http_client_pool
        self.allowed_cidrs: tuple[IPNetwork, ...] | None = (
            tuple(allowed_cidrs) if allowed_cidrs is not None else None
        )
        self.require_explicit_cidr = require_explicit_cidr

    def decrypt_headers(self, provider: ProviderSnapshot) -> dict[str, str]:
        if not provider.custom_headers_enc:
            return {}
        raw = self.cipher.decrypt(
            provider.custom_headers_enc,
            aad=f"provider_headers:{provider.id}",
        )
        parsed = loads(raw)
        return {str(k): str(v) for k, v in parsed.items()} if isinstance(parsed, dict) else {}

    def decrypt_key(self, cred: CredentialSnapshot | None) -> str | None:
        if cred is None:
            return None
        return self.cipher.decrypt(cred.secret_enc, aad=f"provider_credential:{cred.id}")

    async def check_rate_limit(self, provider: ProviderSnapshot, model: ModelSnapshot) -> None:
        if self.limiter is None:
            return
        rpm = int(model.rate_limits.get("rpm") or provider.rate_limits.get("rpm") or 0)
        if rpm <= 0:
            return
        # burst 指定桶容量（如百度 QPS 2）；不给时按每分钟六分之一估，至少 5 个
        burst = int(model.rate_limits.get("burst") or provider.rate_limits.get("burst") or 0)
        default_burst = max(_MIN_DEFAULT_BURST, rpm // _DEFAULT_BURST_DIVISOR)
        capacity = max(1, min(rpm, burst if burst > 0 else default_burst))
        decision = await self.limiter.consume(
            f"model:{provider.id}:{model.id}",
            capacity=capacity,
            refill_rate_per_sec=rpm / _SECONDS_PER_MINUTE,
        )
        if not decision.allowed:
            raise LocalRateLimitedError(
                f"触发平台本地网关令牌桶限流 (RPM={rpm})",
                retry_after_seconds=max(1.0, decision.retry_after_seconds),
            )

    def build_connection(
        self,
        provider: ProviderSnapshot,
        model: ModelSnapshot,
        endpoint: EndpointSnapshot,
        cred: CredentialSnapshot | None,
        *,
        provider_protocol: ProtocolKind | None = None,
    ) -> UpstreamConnection:
        resolved_proto = model.resolve_protocol(provider_protocol or provider.chat_protocol)
        if resolved_proto is None:
            resolved_proto = provider.chat_protocol

        is_self = provider.hosting_type == HostingType.SELF_HOSTED
        allowed_hosts = extract_self_hosted_allowed_hosts(
            provider,
            allowed_cidrs=self.allowed_cidrs,
            require_explicit_cidr=self.require_explicit_cidr,
            resolver=self.host_resolver,
        )
        return UpstreamConnection(
            provider_id=provider.id,
            model_name=model.model_name,
            protocol=resolved_proto,
            dialect=provider.dialect,
            base_url=endpoint.base_url,
            rerank_url=provider.rerank_url,
            auth_type=provider.auth_type,
            api_key=self.decrypt_key(cred),
            custom_headers=self.decrypt_headers(provider),
            api_options=dict(model.api_options),
            proxy_url=provider.proxy_url,
            allow_private=is_self,
            allowed_hosts=allowed_hosts,
            allowed_cidrs=self.allowed_cidrs,
            require_explicit_cidr=self.require_explicit_cidr,
            ttft_timeout_seconds=model.ttft_timeout_seconds,
            total_timeout_seconds=model.total_timeout_seconds,
            resolver=self.host_resolver,
            transport=self.transport_override,
            http_client_pool=self.http_client_pool,
            oauth_cache=self.oauth_cache,
        )

    async def handle_cred_error(
        self,
        cred: CredentialSnapshot | None,
        exc: ModelGatewayError,
        *,
        model_id: str,
    ) -> None:
        """可换 Key 的错误记冷却；模型级只记 Key 池（进程内与 Redis），凭据级还写凭据行。

        每次尝试失败都经过这里：先给异常记上这次尝试的渠道，全部失败时失败计量按它记。
        """
        exc.attempt = FailedAttempt(
            provider_id=cred.provider_id if cred is not None else None,
            model_id=model_id,
            credential_id=cred.id if cred is not None else None,
        )
        if cred is None or not exc.switch_key_eligible:
            return
        status, until = await self.key_pool.mark_failure_async(cred.id, exc, model_id=model_id)
        if scoped_model_id(exc, model_id) is not None:
            return
        await self.store.mark_credential_cooldown(
            cred.id,
            status=status,
            cooldown_until=until,
            error_message=str(exc),
        )

    async def handle_cred_success(self, cred: CredentialSnapshot | None) -> None:
        """调用成功：快照里这把凭据处于冷却、额度用尽或失效时复位，状态正常不写库。

        复位是尽力而为：写库或 Redis 出错只记日志，不能把已经成功的调用变成失败。
        """
        if cred is None or cred.status in _NO_RESET_STATUSES:
            return
        try:
            await self.key_pool.clear_credential_cooldown_async(cred.id)
            await self.store.reset_credential_status(cred.id)
        except Exception as exc:
            logger.warning("Failed to reset credential %s after success: %s", cred.id, exc)

    @staticmethod
    def resolve_transition(
        cand: ResolvedCandidate,
        *,
        ep_idx: int,
        key_idx: int,
        cand_idx: int,
        prev_err: str | None,
    ) -> tuple[TransitionKind, str | None]:
        if cand_idx > 0:
            return "degraded", prev_err or cand.reason or "fallback_chain"
        if ep_idx > 0:
            return "endpoint_failover", prev_err or "self_hosted_endpoint_failover"
        if key_idx > 0:
            return "key_failover", prev_err or "backup_credential_failover"
        t: TransitionKind = (
            cand.transition  # type: ignore[assignment]
            if cand.transition in {"direct", "upgraded", "degraded"}
            else "direct"
        )
        return t, cand.reason

    async def record_usage_and_span(
        self,
        *,
        span_name: str,
        requested_target: str,
        candidate: ResolvedCandidate,
        credential_id: str | None,
        category: ModelCategory,
        usage: TokenUsage,
        latency_ms: float,
        ttft_ms: float | None,
        transition: str,
        reason: str | None,
        attribution: AttributionContext,
        status: str = "ok",
        error_code: str | None = None,
        idempotency_key: str | None = None,
    ) -> float:
        """统一核算多维费用、发送 OpenTelemetry GenAI Span 与 Prometheus 指标并落库计量记录。

        idempotency_key 相同的计量只落一行（如同一个上游作业的完成计量），由仓储保证。
        """
        model = candidate.model
        provider = candidate.provider
        cost_cny = calculate_cost_cny(usage, model.pricing)

        with tracer.start_as_current_span(span_name) as span:
            attrs = build_genai_span_attributes(
                provider=provider.preset_key,
                request_model=requested_target,
                response_model=model.model_name,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens + usage.reasoning_tokens,
                agent_id=attribution.agent_id,
                agent_version_id=attribution.agent_version_id,
                run_id=attribution.run_id,
                department_id=attribution.department_id,
            )
            attrs["gen_ai.billing.unit"] = usage.billing_unit.value
            attrs["gen_ai.billing.quantity"] = usage.unit_quantity
            span.set_attributes(attrs)

        if self.telemetry is not None:
            self.telemetry.record_llm_call(
                LlmCallMetric(
                    provider=provider.preset_key,
                    model=model.model_name,
                    status=status,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens + usage.reasoning_tokens,
                )
            )

        await self.store.record_usage(
            UsageLogRecord(
                provider_id=provider.id,
                model_id=model.id,
                credential_id=credential_id,
                category=category.value,
                agent_id=attribution.agent_id,
                agent_version_id=attribution.agent_version_id,
                user_id=attribution.user_id,
                department_id=attribution.department_id,
                conversation_id=attribution.conversation_id,
                run_id=attribution.run_id,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                reasoning_tokens=usage.reasoning_tokens,
                cached_input_tokens=usage.cached_input_tokens,
                estimated_usage=usage.estimated,
                billing_unit=usage.billing_unit.value,
                unit_quantity=usage.unit_quantity,
                usage_metrics=dict(usage.extra_metrics),
                cost_cny=cost_cny,
                ttft_ms=ttft_ms,
                latency_ms=latency_ms,
                transition=transition,
                transition_reason=reason,
                status=status,
                error_code=error_code,
                idempotency_key=idempotency_key,
                kb_id=attribution.kb_id,
                document_id=attribution.document_id,
                purpose=attribution.purpose.value if attribution.purpose is not None else None,
                # 调用方请求的原样目标（别名、模型 id 或 space:<id>），不是解析后的模型
                requested_target=requested_target,
            )
        )
        return cost_cny

    async def execute_unary[T](
        self,
        *,
        plan: Sequence[ResolvedCandidate],
        requested_target: str,
        invoke_fn: Callable[[ResolvedCandidate, UpstreamConnection], Awaitable[T]],
        resolve_default_protocol: Callable[[ProviderSnapshot], ProtocolKind | None] | None = None,
        resolve_trace_url: Callable[[ProviderSnapshot, EndpointSnapshot], str] | None = None,
        affinity_key: str = "",
        allow_context_window_upgrade: bool = False,
        idempotent: bool = True,
        preferred_credential_id: str | None = None,
    ) -> UnaryExecutionOutcome[T]:
        """跨非流式/作业提交型 API 复用的三层容灾（候选模型 -> 自建节点 -> 多 Key 池）执行内核。"""
        attempts = 0
        last_error: ModelGatewayError | None = None
        last_reason: str | None = None
        plan = _pinned(plan)

        for cand_idx, cand in enumerate(plan):
            model, provider = cand.model, cand.provider
            default_proto = (
                resolve_default_protocol(provider)
                if resolve_default_protocol is not None
                else provider.chat_protocol
            )
            effective_proto = model.resolve_protocol(default_proto)
            if effective_proto is None:
                continue

            endpoints = self.self_hosted.select_ordered_endpoints(
                provider,
                affinity_key=affinity_key,
            )
            try:
                credentials = await self.key_pool.select_ordered_credentials_async(
                    provider, model_id=model.id
                )
            except ModelGatewayError as cred_exc:
                last_error = cred_exc
                last_reason = cred_exc.code
                continue

            if preferred_credential_id is not None:
                matched: list[CredentialSnapshot | None] = [
                    c for c in credentials if c is not None and c.id == preferred_credential_id
                ]
                if matched:
                    credentials = matched
                else:
                    direct_cred = next(
                        (c for c in provider.credentials if c.id == preferred_credential_id),
                        None,
                    )
                    if direct_cred is not None:
                        credentials = [direct_cred]

            move_next_model = False
            for ep_idx, ep in enumerate(endpoints):
                if move_next_model:
                    break
                for key_idx, cred in enumerate(credentials):
                    attempts += 1
                    started = time.perf_counter()
                    try:
                        await self.check_rate_limit(provider, model)
                        conn = self.build_connection(
                            provider,
                            model,
                            ep,
                            cred,
                            provider_protocol=effective_proto,
                        )
                        async with self.self_hosted.acquire_slot(
                            ep,
                            is_self_hosted=provider.hosting_type == HostingType.SELF_HOSTED,
                        ):
                            raw_result = await invoke_fn(cand, conn)

                        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
                        trans, reason = self.resolve_transition(
                            cand,
                            ep_idx=ep_idx,
                            key_idx=key_idx,
                            cand_idx=cand_idx,
                            prev_err=last_reason,
                        )
                        trace_url = (
                            resolve_trace_url(provider, ep)
                            if resolve_trace_url is not None
                            else ep.base_url
                        )
                        route_trace = RouteDecisionTrace(
                            requested_target=requested_target,
                            resolved_model_id=model.id,
                            resolved_model_name=model.model_name,
                            provider_id=provider.id,
                            credential_id=cred.id if cred else None,
                            endpoint_url=trace_url,
                            transition=trans,
                            reason=reason,
                            attempts=attempts,
                        )
                        await self.handle_cred_success(cred)
                        return UnaryExecutionOutcome(
                            raw=raw_result,
                            candidate=cand,
                            credential=cred,
                            endpoint=ep,
                            protocol=effective_proto,
                            route_trace=route_trace,
                            latency_ms=latency_ms,
                        )
                    except ModelGatewayError as exc:
                        last_error = exc
                        last_reason = exc.code
                        await self.handle_cred_error(cred, exc, model_id=model.id)
                        if exc.code == "SELF_HOSTED_CONCURRENCY_FULL":
                            break
                        if isinstance(exc, ContextLengthExceededError):
                            if allow_context_window_upgrade and any(
                                nxt.model.max_context_tokens > model.max_context_tokens
                                for nxt in plan[cand_idx + 1 :]
                            ):
                                move_next_model = True
                                break
                            raise
                        # 非幂等调用若请求可能已送达上游，禁止自动切 Key 或降级以防重复扣费
                        if not idempotent and exc.request_possibly_sent:
                            raise
                        if exc.switch_key_eligible and (key_idx + 1 < len(credentials)):
                            continue
                        if exc.fallback_model_eligible:
                            break
                        raise

        raise last_error or ModelUpstreamUnavailableError("无可用模型候选完成调用")

    async def execute_guarded_stream[ItemT](
        self,
        *,
        plan: Sequence[ResolvedCandidate],
        requested_target: str,
        open_stream_fn: Callable[[ResolvedCandidate, UpstreamConnection], AsyncIterator[ItemT]],
        is_payload_item: Callable[[ItemT], bool] = lambda _: True,
        affinity_key: str = "",
    ) -> AsyncIterator[
        tuple[ItemT, ResolvedCandidate, CredentialSnapshot | None, RouteDecisionTrace, float]
    ]:
        """通用流式容灾生成器（同时适用于 SSE 对话事件流与 TTS 二进制音频分片流）。

        严格遵守首包分界线铁律：
        - 首个有效 payload 吐出前发生 429/401/503/TTFT 超时/自建满载，自动切 Key、切节点或降级；
        - 一旦首个有效 payload 已向下游吐出，严禁中途静默切换其他模型拼接。
        """
        attempts = 0
        last_error: ModelGatewayError | None = None
        last_reason: str | None = None
        plan = _pinned(plan)

        for cand_idx, cand in enumerate(plan):
            model, provider = cand.model, cand.provider
            effective_proto = model.resolve_protocol(provider.chat_protocol)
            if effective_proto is None:
                continue

            endpoints = self.self_hosted.select_ordered_endpoints(
                provider,
                affinity_key=affinity_key,
            )
            try:
                credentials = await self.key_pool.select_ordered_credentials_async(
                    provider, model_id=model.id
                )
            except ModelGatewayError as cred_exc:
                last_error = cred_exc
                last_reason = cred_exc.code
                continue

            for ep_idx, ep in enumerate(endpoints):
                for key_idx, cred in enumerate(credentials):
                    attempts += 1
                    started = time.perf_counter()
                    emitted_payload = False
                    try:
                        await self.check_rate_limit(provider, model)
                        conn = self.build_connection(
                            provider,
                            model,
                            ep,
                            cred,
                            provider_protocol=effective_proto,
                        )
                        trans, reason = self.resolve_transition(
                            cand,
                            ep_idx=ep_idx,
                            key_idx=key_idx,
                            cand_idx=cand_idx,
                            prev_err=last_reason,
                        )
                        route_trace = RouteDecisionTrace(
                            requested_target=requested_target,
                            resolved_model_id=model.id,
                            resolved_model_name=model.model_name,
                            provider_id=provider.id,
                            credential_id=cred.id if cred else None,
                            endpoint_url=ep.base_url,
                            transition=trans,
                            reason=reason,
                            attempts=attempts,
                        )

                        async with self.self_hosted.acquire_slot(
                            ep,
                            is_self_hosted=provider.hosting_type == HostingType.SELF_HOSTED,
                        ):
                            guarded = enforce_ttft_and_idle_timeout(
                                open_stream_fn(cand, conn),
                                ttft_timeout_seconds=conn.ttft_timeout_seconds,
                                idle_timeout_seconds=conn.idle_timeout_seconds,
                            )
                            async for item in guarded:
                                if is_payload_item(item):
                                    emitted_payload = True
                                yield item, cand, cred, route_trace, started
                        await self.handle_cred_success(cred)
                        return
                    except ModelGatewayError as exc:
                        if emitted_payload:
                            raise
                        last_error = exc
                        last_reason = exc.code
                        await self.handle_cred_error(cred, exc, model_id=model.id)
                        if exc.code == "SELF_HOSTED_CONCURRENCY_FULL":
                            break
                        if exc.switch_key_eligible and (key_idx + 1 < len(credentials)):
                            continue
                        if exc.fallback_model_eligible:
                            break
                        raise

        raise last_error or ModelUpstreamUnavailableError("无可用模型候选完成流式请求")
