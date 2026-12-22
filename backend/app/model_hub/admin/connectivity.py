"""凭据单测与路由测试（docs/design/model-hub-v2.md 第 6.3、6.6 节）。

- 凭据单测：在单模型探针（只走被测模型自己这条渠道）上再指定这把凭据；
  调用后核对实际用的凭据，不让别的 Key 兜底成假成功。
- 路由测试：走完整规划（允许备用），看别名现在实际落到哪个模型。
探针用途都记 connectivity_test；经网关的调用失败时由 UsageFailureRecorder 记一行。
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.core.crypto import EnvelopeCipher
from app.core.errors import AppError
from app.model_hub.admin_service import ModelHubAdminService
from app.model_hub.credential_checks import (
    AuthProbeOptions,
    pick_probe_credential,
    probe_credential_auth,
    supports_auth_probe,
)
from app.model_hub.domain import (
    AttributionContext,
    CanonicalMessage,
    ChatRequest,
    ModelCatalogStore,
    ModelCategory,
    ModelGatewayError,
    ModerationRequest,
    RerankRequest,
    RouteDecisionTrace,
    SpeechSynthesizeRequest,
    UsagePurpose,
)
from app.model_hub.domain.snapshots import (
    CredentialSnapshot,
    ModelSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)
from app.model_hub.gateway import ModelGateway, pin_credential
from app.model_hub.routing import ModelRoutingPlanner
from app.model_hub.schemas import ConnectivityTestOut
from app.model_hub.schemas.manage import RouteTestOut
from app.model_hub.usage_recorder import UsageFailureRecorder

__all__ = ["ConnectivityProbes", "ProbeDeps"]

_MS_PER_SECOND = 1000.0
_LATENCY_DIGITS = 2
_PROBE_TEXT = "ping"
_PROBE_MAX_OUTPUT_TOKENS = 16
_PREVIEW_CHARS = 80
_UNSUPPORTED = "该类别暂不支持连通测试"
_PIN_UNSUPPORTED = "该类别暂不支持指定凭据测试"
_AUTH_ONLY = "鉴权通过，未调用模型"
# 单模型探针经网关调上游、能透传指定凭据的类别；语音合成走流式执行内核，不支持指定凭据
_PINNABLE = frozenset(
    {ModelCategory.LLM, ModelCategory.EMBEDDING, ModelCategory.RERANK, ModelCategory.MODERATION}
)

type ProbeResult = tuple[RouteDecisionTrace, float, str]
type RouteProbe = Callable[[str, AttributionContext], Awaitable[ProbeResult]]


@dataclass(frozen=True, slots=True)
class ProbeDeps:
    catalog: ModelCatalogStore
    gateway: ModelGateway
    cipher: EnvelopeCipher
    # 单模型连通测试（只走被测模型这条渠道）；不带审计会话，审计由管理面记
    model_probe: ModelHubAdminService
    auth_options: AuthProbeOptions


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * _MS_PER_SECOND, _LATENCY_DIGITS)


def _failed(model: ModelSnapshot, latency_ms: float, detail: str) -> ConnectivityTestOut:
    return ConnectivityTestOut(
        ok=False, model_id=model.id, category=model.category, latency_ms=latency_ms, detail=detail
    )


def _error_detail(exc: AppError) -> str:
    return f"[{exc.code}] {exc.detail or exc.title}"


def _route_failed(route: RouteGroupSnapshot, latency_ms: float, detail: str) -> RouteTestOut:
    return RouteTestOut(
        ok=False,
        model_id=route.primary_model_id,
        category=route.category,
        latency_ms=latency_ms,
        detail=detail,
        served_model_id=None,
        transition=None,
    )


class ConnectivityProbes:
    def __init__(self, deps: ProbeDeps) -> None:
        self._deps = deps
        self._recorder = UsageFailureRecorder(deps.catalog, telemetry=deps.gateway.telemetry)
        self._route_probes: dict[ModelCategory, RouteProbe] = {
            ModelCategory.LLM: self._chat,
            ModelCategory.RERANK: self._rerank,
            ModelCategory.MODERATION: self._moderate,
            ModelCategory.SPEECH_TTS: self._synthesize,
        }

    # --- 凭据单测 ---

    async def test_credential(
        self, provider: ProviderSnapshot, credential: CredentialSnapshot, model: ModelSnapshot
    ) -> ConnectivityTestOut:
        """冷却中、无效的凭据也直接用它（执行内核的 preferred_credential_id）。"""
        if model.category == ModelCategory.SPEECH_TTS:
            return _failed(model, 0.0, _PIN_UNSUPPORTED)
        if model.category not in _PINNABLE:
            return await self._auth_probe(provider, credential, model)
        with pin_credential(credential.id):
            result = await self._deps.model_probe.test_model_connectivity(model.id)
        if result.ok and result.credential_id != credential.id:
            return _failed(model, result.latency_ms, f"实际调用用的是凭据 {result.credential_id}")
        return result

    async def _auth_probe(
        self, provider: ProviderSnapshot, credential: CredentialSnapshot, model: ModelSnapshot
    ) -> ConnectivityTestOut:
        """文档解析、语音识别、生图调一次就计费：只用这把凭据换一次令牌。"""
        started = time.perf_counter()
        if not supports_auth_probe(provider.auth_type):
            return _failed(model, _elapsed_ms(started), _UNSUPPORTED)
        secret = self._deps.cipher.decrypt(
            credential.secret_enc, aad=f"provider_credential:{credential.id}"
        )
        try:
            url = await probe_credential_auth(provider, secret, self._deps.auth_options)
        except ModelGatewayError as exc:
            return _failed(model, _elapsed_ms(started), _error_detail(exc))
        return ConnectivityTestOut(
            ok=True,
            model_id=model.id,
            category=model.category,
            latency_ms=_elapsed_ms(started),
            detail=_AUTH_ONLY,
            credential_id=credential.id,
            endpoint_url=url,
        )

    # --- 路由测试 ---

    async def test_route(self, route: RouteGroupSnapshot) -> RouteTestOut:
        attr = AttributionContext(
            max_data_residency=route.max_data_residency, purpose=UsagePurpose.CONNECTIVITY_TEST
        )
        started = time.perf_counter()
        probe = self._route_probes.get(route.category)
        if route.category == ModelCategory.EMBEDDING:
            # 向量化按向量空间调用，不经路由别名（MH-B1 已不让建）
            return _route_failed(route, 0.0, _UNSUPPORTED)
        try:
            if probe is None:
                return await self._route_auth_probe(route, started)
            trace, latency_ms, detail = await self._recorder.guard(
                probe(route.alias, attr),
                category=route.category,
                requested_target=route.alias,
                attribution=attr,
            )
        except AppError as exc:
            # 路由停用、主模型不可用、驻留越界也是测试结果的一种，如实返回
            return _route_failed(route, _elapsed_ms(started), _error_detail(exc))
        return RouteTestOut(
            ok=True,
            model_id=route.primary_model_id,
            category=route.category,
            latency_ms=latency_ms,
            detail=detail,
            credential_id=trace.credential_id,
            endpoint_url=trace.endpoint_url,
            served_model_id=trace.resolved_model_id,
            transition=trace.transition,
        )

    async def _route_auth_probe(self, route: RouteGroupSnapshot, started: float) -> RouteTestOut:
        """调一次就计费的类别：按规划取第一个候选，用它的凭据换一次令牌。"""
        plan = await ModelRoutingPlanner(self._deps.catalog).build_category_plan(
            category=route.category,
            target=route.alias,
            max_data_residency=route.max_data_residency,
        )
        first = plan[0]
        cred = pick_probe_credential(first.provider)
        result = RouteTestOut(
            ok=False,
            model_id=route.primary_model_id,
            category=route.category,
            latency_ms=0.0,
            detail=_UNSUPPORTED if cred is not None else "没有可用凭据",
            served_model_id=first.model.id,
            transition=first.transition,
        )
        if cred is None or not supports_auth_probe(first.provider.auth_type):
            return result.model_copy(update={"latency_ms": _elapsed_ms(started)})
        secret = self._deps.cipher.decrypt(cred.secret_enc, aad=f"provider_credential:{cred.id}")
        url = await probe_credential_auth(first.provider, secret, self._deps.auth_options)
        return result.model_copy(
            update={
                "ok": True,
                "latency_ms": _elapsed_ms(started),
                "detail": _AUTH_ONLY,
                "credential_id": cred.id,
                "endpoint_url": url,
            }
        )

    async def _chat(self, alias: str, attr: AttributionContext) -> ProbeResult:
        resp = await self._deps.gateway.chat(
            ChatRequest(
                model_or_route=alias,
                messages=(CanonicalMessage.user(_PROBE_TEXT),),
                max_output_tokens=_PROBE_MAX_OUTPUT_TOKENS,
                temperature=0.0,
                attribution=attr,
            )
        )
        preview = resp.text.strip()[:_PREVIEW_CHARS] or "<ok>"
        return resp.route_trace, resp.latency_ms, f"对话探针响应正常: {preview}"

    async def _rerank(self, alias: str, attr: AttributionContext) -> ProbeResult:
        resp = await self._deps.gateway.rerank(
            RerankRequest(
                model_or_route=alias,
                query=_PROBE_TEXT,
                documents=(_PROBE_TEXT,),
                top_n=1,
                attribution=attr,
            )
        )
        return resp.route_trace, resp.latency_ms, f"重排探针响应正常，返回条目数: {len(resp.items)}"

    async def _moderate(self, alias: str, attr: AttributionContext) -> ProbeResult:
        resp = await self._deps.gateway.moderate(
            ModerationRequest(model_or_route=alias, text=_PROBE_TEXT, attribution=attr)
        )
        return resp.route_trace, resp.latency_ms, f"安全审核探针响应正常 (flagged={resp.flagged})"

    async def _synthesize(self, alias: str, attr: AttributionContext) -> ProbeResult:
        resp = await self._deps.gateway.synthesize(
            SpeechSynthesizeRequest(model_or_route=alias, text=_PROBE_TEXT, attribution=attr)
        )
        return resp.route_trace, resp.latency_ms, f"语音合成探针响应正常 ({len(resp.audio_bytes)}B)"
