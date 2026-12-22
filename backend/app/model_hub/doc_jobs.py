"""文档解析异步作业编排（docs/design/knowledge-v1.md 第 4.5 节）。

和网关同层：提交按路由候选逐个尝试，走执行内核（限流、凭据冷却、驻留级别校验、计量）；
轮询成功后由驱动下载结果、归一化成版面块。gateway.py 已经超过 500 行，作业编排单独放在这里。

- 提交是非幂等调用：只有确定没送达上游的失败（限流、额度、凭据、连不上）才换 Key 或换候选；
  超时、5xx 之后不再重试，免得同一份文件建两个作业、扣两次费。
- 轮询钉死在句柄里的模型、供应商、凭据上：作业建在哪个应用下就只能在那里查，
  上游后来失败也不换模型。
- 计量只在作业第一次轮询到终态且上游给出计费页数时记一次。计量带上按上游作业号算的幂等键，
  轮询到终态后没来得及保存句柄就崩溃、拿旧句柄再轮询时，仓储不会再记第二行。
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, replace
from http import HTTPStatus

import httpx

from app.core.crypto import EnvelopeCipher
from app.core.http_client import HttpClientPool
from app.core.http_safety import HostResolver, IPNetwork
from app.core.redis import TokenBucketLimiter
from app.core.telemetry import TelemetryManager
from app.model_hub.adapters import (
    DriverRegistry,
    OAuth2TokenCache,
    default_driver_registry,
    default_oauth2_token_cache,
)
from app.model_hub.adapters.doc_parse_job import RawDocParseJobState
from app.model_hub.domain import (
    AsyncJobStatus,
    DocumentParseJobHandle,
    DocumentParseJobRequest,
    DocumentParseJobResult,
    ModelCatalogStore,
    ModelCategory,
    ModelGatewayError,
)
from app.model_hub.domain.snapshots import ResolvedCandidate
from app.model_hub.execution import ResilientExecutionEngine, UnaryExecutionOutcome
from app.model_hub.routing import (
    CredentialPoolManager,
    ModelRoutingPlanner,
    SelfHostedClusterManager,
)

__all__ = ["DocumentParseJobRunner", "JobRunnerDeps"]


@dataclass(frozen=True, slots=True)
class JobRunnerDeps:
    """和网关相同的一组依赖：作业编排自建一份路由规划器与执行内核。"""

    store: ModelCatalogStore
    cipher: EnvelopeCipher
    limiter: TokenBucketLimiter | None = None
    telemetry: TelemetryManager | None = None
    key_pool: CredentialPoolManager | None = None
    self_hosted: SelfHostedClusterManager | None = None
    oauth_cache: OAuth2TokenCache = default_oauth2_token_cache
    host_resolver: HostResolver | None = None
    transport_override: httpx.AsyncBaseTransport | None = None
    http_client_pool: HttpClientPool | None = None
    allowed_cidrs: Sequence[IPNetwork] | None = None
    require_explicit_cidr: bool = False


def completion_usage_key(provider_id: str, model_id: str, upstream_job_id: str | None) -> str:
    """作业完成计量的幂等键：同一供应商、同一模型下的同一个上游作业号只记一次。

    上游作业号长度不受控，取摘要定长；分隔符防止不同的三元组拼出同一个串。
    """
    material = "\x1f".join((provider_id, model_id, upstream_job_id or ""))
    return f"doc_parse_job:{hashlib.sha256(material.encode()).hexdigest()}"


def _unsupported(target: str) -> ModelGatewayError:
    return ModelGatewayError(
        status_code=HTTPStatus.NOT_IMPLEMENTED,
        code="DOC_PARSE_JOB_UNSUPPORTED",
        title="文档解析作业暂不可用",
        detail=f"{target} 的候选模型都不支持文档解析作业",
    )


class DocumentParseJobRunner:
    """文档解析作业：提交拿句柄，轮询拿结果。句柄可以落库，跨进程、跨重启继续轮询。"""

    def __init__(
        self,
        deps: JobRunnerDeps,
        *,
        drivers: DriverRegistry = default_driver_registry,
    ) -> None:
        self._deps = deps
        self._drivers = drivers
        self._planner = ModelRoutingPlanner(deps.store)
        self._engine = ResilientExecutionEngine(
            store=deps.store,
            cipher=deps.cipher,
            limiter=deps.limiter,
            telemetry=deps.telemetry,
            key_pool=deps.key_pool,
            self_hosted=deps.self_hosted,
            oauth_cache=deps.oauth_cache,
            host_resolver=deps.host_resolver,
            transport_override=deps.transport_override,
            http_client_pool=deps.http_client_pool,
            allowed_cidrs=deps.allowed_cidrs,
            require_explicit_cidr=deps.require_explicit_cidr,
        )

    def _job_capable(self, candidate: ResolvedCandidate) -> bool:
        protocol = candidate.model.resolve_protocol(candidate.provider.chat_protocol)
        return self._drivers.supports_doc_parse_job(protocol)

    async def submit(self, request: DocumentParseJobRequest) -> DocumentParseJobHandle:
        # 驻留级别在规划阶段校验：主候选越界直接 403，备选越界被滤掉，都不会发出请求
        plan = await self._planner.build_category_plan(
            category=ModelCategory.OCR_DOC,
            target=request.model_or_route,
            explicit_fallbacks=request.fallback_models,
            max_data_residency=request.attribution.max_data_residency,
        )
        runnable = [cand for cand in plan if self._job_capable(cand)]
        if not runnable:
            raise _unsupported(request.model_or_route)
        outcome = await self._engine.execute_unary(
            plan=runnable,
            requested_target=request.model_or_route,
            invoke_fn=lambda _c, conn: self._drivers.get_doc_parse_job_driver(conn.protocol).submit(
                conn, request
            ),
            idempotent=False,
        )
        raw = outcome.raw
        return DocumentParseJobHandle(
            provider_id=outcome.candidate.provider.id,
            model_id=outcome.candidate.model.id,
            model_name=outcome.candidate.model.model_name,
            protocol=outcome.protocol,
            credential_id=outcome.route_trace.credential_id,
            endpoint_url=outcome.route_trace.endpoint_url,
            status=raw.status,
            upstream_job_id=raw.upstream_job_id,
            error_code=raw.error_code,
            error_detail=raw.error_detail,
            page_count=raw.page_count,
            attribution=request.attribution,
            requested_target=request.model_or_route,
        )

    async def _pinned_candidate(self, handle: DocumentParseJobHandle) -> ResolvedCandidate:
        model = await self._deps.store.get_model(handle.model_id)
        provider = await self._deps.store.get_provider(handle.provider_id)
        if model is None or provider is None:
            raise ModelGatewayError(
                status_code=HTTPStatus.NOT_FOUND,
                code="DOC_PARSE_JOB_MODEL_GONE",
                title="作业关联的模型或供应商已被移除",
            )
        return ResolvedCandidate(model=model, provider=provider)

    async def _record_completion(
        self,
        handle: DocumentParseJobHandle,
        outcome: UnaryExecutionOutcome[RawDocParseJobState],
    ) -> float:
        raw = outcome.raw
        succeeded = raw.status == AsyncJobStatus.SUCCEEDED
        key = completion_usage_key(handle.provider_id, handle.model_id, handle.upstream_job_id)
        # 知识库、文档、用途随句柄的归属进流水；旧句柄没有请求目标，退回解析后的模型
        return await self._engine.record_usage_and_span(
            span_name="model_hub.doc_parse_job.complete",
            requested_target=handle.requested_target or handle.model_id,
            candidate=outcome.candidate,
            credential_id=outcome.route_trace.credential_id,
            category=ModelCategory.OCR_DOC,
            usage=raw.usage,
            latency_ms=outcome.latency_ms,
            ttft_ms=None,
            transition="direct",
            reason=None,
            attribution=handle.attribution,
            status="ok" if succeeded else "error",
            error_code=None if succeeded else raw.error_code,
            idempotency_key=key,
        )

    async def poll(self, handle: DocumentParseJobHandle) -> DocumentParseJobResult:
        if handle.status == AsyncJobStatus.FAILED:
            return DocumentParseJobResult(handle=handle)
        if not handle.upstream_job_id:
            raise ModelGatewayError(
                status_code=HTTPStatus.BAD_REQUEST,
                code="DOC_PARSE_JOB_ID_MISSING",
                title="作业句柄缺少上游作业号，无法轮询",
            )
        candidate = await self._pinned_candidate(handle)
        driver = self._drivers.get_doc_parse_job_driver(handle.protocol)
        job_id = handle.upstream_job_id
        outcome = await self._engine.execute_unary(
            plan=[candidate],
            requested_target=handle.model_id,
            invoke_fn=lambda _c, conn: driver.poll(conn, job_id),
            resolve_default_protocol=lambda _p: handle.protocol,
            preferred_credential_id=handle.credential_id,
        )
        raw = outcome.raw
        cost = handle.cost_cny
        terminal = raw.status in {AsyncJobStatus.SUCCEEDED, AsyncJobStatus.FAILED}
        # 已成功的句柄再轮询只重新拿结果，不重复计费
        if terminal and handle.status != AsyncJobStatus.SUCCEEDED and raw.usage.unit_quantity > 0:
            cost = await self._record_completion(handle, outcome)
        updated = replace(
            handle,
            status=raw.status,
            error_code=raw.error_code,
            error_detail=raw.error_detail,
            page_count=raw.page_count if raw.page_count is not None else handle.page_count,
            cost_cny=cost,
        )
        blocks = raw.blocks if raw.status == AsyncJobStatus.SUCCEEDED else ()
        return DocumentParseJobResult(handle=updated, blocks=blocks)
