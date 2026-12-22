"""失败调用的计量（docs/design/model-hub-v2.md 第 4 节）。

成功行由网关在 execution.record_usage_and_span 里记；这里在网关外层兜住模型中心的错误，
记一行 status=error 再原样抛出。不进 execute_unary（它的嵌套违规基线已经是 6）。

同一次失败只记一行：
- 单次调用的成功行是网关返回前的最后一步，之后不会再抛模型中心的错误：抛错就说明没有成功行；
- 流式的成功行记在终止项（对话的 stream.end、语音合成的 is_final 分片）之前：见过终止项再出错不记；
- 主模型失败、备用成功不会抛到这里，只有网关记的那一行成功；
- 同一个异常对象再穿过一层 guard（调用方原样再抛进另一次调用）也只记第一次。
"""

from __future__ import annotations

import logging
import time
import weakref
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, replace
from typing import Protocol

from app.core.errors import AppError
from app.core.telemetry import LLM_CALL_ERROR, LlmCallMetric, TelemetryManager
from app.model_hub.domain import (
    AttributionContext,
    ChatRequest,
    ChatResponse,
    ChatStreamEvent,
    DocumentParseJobHandle,
    DocumentParseJobRequest,
    DocumentParseRequest,
    DocumentParseResponse,
    EmbedRequest,
    EmbedResponse,
    MediaJobHandle,
    MediaJobSubmitRequest,
    ModelCatalogStore,
    ModelCategory,
    ModelGatewayError,
    ModerationRequest,
    ModerationResponse,
    RealtimeSessionRequest,
    RealtimeSessionTicket,
    RerankRequest,
    RerankResponse,
    RouteDecisionTrace,
    SpeechAudioChunk,
    SpeechSynthesizeRequest,
    SpeechSynthesizeResponse,
    SpeechTranscribeRequest,
    SpeechTranscribeResponse,
    UsageLogRecord,
)
from app.model_hub.domain.exceptions import FailedAttempt

__all__ = ["CallTarget", "MeteredGateway", "StreamMark", "UsageFailureRecorder"]

logger = logging.getLogger("app.model_hub.usage_recorder")

_MS_PER_SECOND = 1000.0
_LATENCY_DIGITS = 2
# 选出候选之前就失败的调用没有供应商和模型，指标标签用它
_UNKNOWN_LABEL = "unknown"
_FAILED_TRANSITION = "failed"
# 已经记过失败行的异常；弱引用，异常对象回收后自动移除
_recorded: weakref.WeakSet[AppError] = weakref.WeakSet()


@dataclass(frozen=True, slots=True)
class CallTarget:
    """失败行里调用方给的那部分：类别、请求的原样目标和归属。"""

    category: ModelCategory
    requested_target: str
    attribution: AttributionContext


@dataclass(frozen=True, slots=True)
class StreamMark:
    """流式的一项：带着哪条渠道的轨迹，是不是终止项（网关已在它之前记了成功行）。"""

    trace: RouteDecisionTrace | None = None
    terminal: bool = False


@dataclass(slots=True)
class _StreamSeen:
    trace: RouteDecisionTrace | None = None
    finished: bool = False

    def update(self, mark: StreamMark) -> None:
        self.trace = mark.trace or self.trace
        self.finished = self.finished or mark.terminal


@dataclass(frozen=True, slots=True)
class _Channel:
    provider_id: str | None = None
    model_id: str | None = None
    credential_id: str | None = None
    provider_label: str = _UNKNOWN_LABEL
    model_label: str = _UNKNOWN_LABEL


def _attempt_of(exc: AppError, trace: RouteDecisionTrace | None) -> FailedAttempt | None:
    attempt = exc.attempt if isinstance(exc, ModelGatewayError) else None
    if attempt is not None or trace is None:
        return attempt
    # 流式吐出内容后中途出错，执行内核不再经过 handle_cred_error：按正在用的这条渠道记
    return FailedAttempt(
        provider_id=trace.provider_id,
        model_id=trace.resolved_model_id,
        credential_id=trace.credential_id,
    )


def _failure_row(
    exc: AppError, target: CallTarget, channel: _Channel, latency_ms: float
) -> UsageLogRecord:
    attr = target.attribution
    return UsageLogRecord(
        provider_id=channel.provider_id,
        model_id=channel.model_id,
        credential_id=channel.credential_id,
        category=target.category.value,
        agent_id=attr.agent_id,
        agent_version_id=attr.agent_version_id,
        user_id=attr.user_id,
        department_id=attr.department_id,
        conversation_id=attr.conversation_id,
        run_id=attr.run_id,
        latency_ms=latency_ms,
        transition=_FAILED_TRANSITION,
        status=LLM_CALL_ERROR,
        error_code=exc.code,
        kb_id=attr.kb_id,
        document_id=attr.document_id,
        purpose=attr.purpose.value if attr.purpose is not None else None,
        requested_target=target.requested_target,
    )


class UsageFailureRecorder:
    """用 store.record_usage（独立事务）落失败行：请求回滚也不丢。"""

    def __init__(
        self, store: ModelCatalogStore, *, telemetry: TelemetryManager | None = None
    ) -> None:
        self._store = store
        self._telemetry = telemetry

    async def guard[T](
        self,
        call: Awaitable[T],
        *,
        category: ModelCategory,
        requested_target: str,
        attribution: AttributionContext,
    ) -> T:
        """call 抛出模型中心的错误时记一行 status=error 再原样抛出；成功时什么都不做。"""
        started = time.perf_counter()
        try:
            return await call
        except AppError as exc:
            target = CallTarget(category, requested_target, attribution)
            await self.record_failure(exc, target, started=started)
            raise

    async def guard_stream[T](
        self,
        stream: AsyncGenerator[T],
        *,
        target: CallTarget,
        watch: Callable[[T], StreamMark],
    ) -> AsyncGenerator[T]:
        """流式：没见到终止项就抛出模型中心的错误时记一行。调用方提前停下（关闭生成器）不记。"""
        started = time.perf_counter()
        seen = _StreamSeen()
        try:
            async with aclosing(stream) as items:
                async for item in items:
                    seen.update(watch(item))
                    yield item
        except AppError as exc:
            if not seen.finished:
                await self.record_failure(exc, target, started=started, trace=seen.trace)
            raise

    async def record_failure(
        self,
        exc: AppError,
        target: CallTarget,
        *,
        started: float,
        trace: RouteDecisionTrace | None = None,
    ) -> None:
        """记一行失败并计数；记账本身出错只写日志，不能盖住原来的错误。"""
        if exc in _recorded:
            return
        _recorded.add(exc)
        latency_ms = round((time.perf_counter() - started) * _MS_PER_SECOND, _LATENCY_DIGITS)
        channel = await self._channel_of(_attempt_of(exc, trace))
        if self._telemetry is not None:
            self._telemetry.record_llm_call(
                LlmCallMetric(
                    provider=channel.provider_label,
                    model=channel.model_label,
                    status=LLM_CALL_ERROR,
                )
            )
        try:
            await self._store.record_usage(_failure_row(exc, target, channel, latency_ms))
        except Exception:
            logger.warning(
                "Failed to record failed model call code=%s target=%s",
                exc.code,
                target.requested_target,
                exc_info=True,
            )

    async def _channel_of(self, attempt: FailedAttempt | None) -> _Channel:
        """补全渠道：没凭据的供应商按模型补 provider_id；指标标签和 Token 计数一致。"""
        if attempt is None:
            return _Channel()
        base = _Channel(
            provider_id=attempt.provider_id,
            model_id=attempt.model_id,
            credential_id=attempt.credential_id,
        )
        try:
            model = await self._store.get_model(attempt.model_id)
            provider_id = attempt.provider_id or (model.provider_id if model else None)
            provider = await self._store.get_provider(provider_id) if provider_id else None
        except Exception:
            logger.warning("Failed to load channel of failed model call", exc_info=True)
            return base
        return replace(
            base,
            provider_id=provider_id,
            provider_label=provider.preset_key if provider else _UNKNOWN_LABEL,
            model_label=model.model_name if model else _UNKNOWN_LABEL,
        )


class TargetedRequest(Protocol):
    """带目标与归属的请求（对话、重排、审核、语音、OCR、生图、文档解析作业都是）。"""

    @property
    def model_or_route(self) -> str: ...

    @property
    def attribution(self) -> AttributionContext: ...


def target_of(category: ModelCategory, request: TargetedRequest) -> CallTarget:
    return CallTarget(category, request.model_or_route, request.attribution)


class RuntimeGateway(Protocol):
    """网关的运行期调用面：usage_recorder 和 gateway 同层，不能 import ModelGateway。"""

    @property
    def telemetry(self) -> TelemetryManager | None: ...

    async def chat(self, request: ChatRequest) -> ChatResponse: ...
    def chat_stream(self, request: ChatRequest) -> AsyncGenerator[ChatStreamEvent]: ...
    async def embed(self, request: EmbedRequest) -> EmbedResponse: ...
    async def rerank(self, request: RerankRequest) -> RerankResponse: ...
    async def moderate(self, request: ModerationRequest) -> ModerationResponse: ...
    async def transcribe(self, request: SpeechTranscribeRequest) -> SpeechTranscribeResponse: ...
    async def synthesize(self, request: SpeechSynthesizeRequest) -> SpeechSynthesizeResponse: ...
    def synthesize_stream(
        self, request: SpeechSynthesizeRequest
    ) -> AsyncGenerator[SpeechAudioChunk]: ...
    async def parse_document(self, request: DocumentParseRequest) -> DocumentParseResponse: ...
    async def submit_media_job(self, request: MediaJobSubmitRequest) -> MediaJobHandle: ...
    async def poll_media_job(self, handle: MediaJobHandle) -> MediaJobHandle: ...
    async def issue_realtime_ticket(
        self, request: RealtimeSessionRequest
    ) -> RealtimeSessionTicket: ...


class DocJobSubmitter(Protocol):
    async def submit(self, request: DocumentParseJobRequest) -> DocumentParseJobHandle: ...


def _watch_chat(event: ChatStreamEvent) -> StreamMark:
    return StreamMark(trace=event.route_trace, terminal=event.kind == "stream.end")


def _watch_tts(chunk: SpeechAudioChunk) -> StreamMark:
    return StreamMark(trace=chunk.route_trace, terminal=chunk.is_final)


class MeteredGateway:
    """带失败计量的网关代理，ModelHubService 的运行期调用都经过它。

    轮询（poll_*）不包：轮询出错多数会重试，作业的终态失败已由 doc_jobs 带幂等键记过；
    实时会话票据不调模型，原样转发。
    """

    def __init__(self, inner: RuntimeGateway, store: ModelCatalogStore) -> None:
        self._inner = inner
        self._recorder = UsageFailureRecorder(store, telemetry=inner.telemetry)

    async def _guard[T](
        self, call: Awaitable[T], category: ModelCategory, request: TargetedRequest
    ) -> T:
        target = target_of(category, request)
        return await self._recorder.guard(
            call,
            category=target.category,
            requested_target=target.requested_target,
            attribution=target.attribution,
        )

    async def chat(self, request: ChatRequest) -> ChatResponse:
        return await self._guard(self._inner.chat(request), ModelCategory.LLM, request)

    def chat_stream(self, request: ChatRequest) -> AsyncGenerator[ChatStreamEvent]:
        return self._recorder.guard_stream(
            self._inner.chat_stream(request),
            target=target_of(ModelCategory.LLM, request),
            watch=_watch_chat,
        )

    async def embed(self, request: EmbedRequest) -> EmbedResponse:
        return await self._recorder.guard(
            self._inner.embed(request),
            category=ModelCategory.EMBEDDING,
            requested_target=f"space:{request.space_id}",
            attribution=request.attribution,
        )

    async def rerank(self, request: RerankRequest) -> RerankResponse:
        return await self._guard(self._inner.rerank(request), ModelCategory.RERANK, request)

    async def moderate(self, request: ModerationRequest) -> ModerationResponse:
        call = self._inner.moderate(request)
        return await self._guard(call, ModelCategory.MODERATION, request)

    async def transcribe(self, request: SpeechTranscribeRequest) -> SpeechTranscribeResponse:
        call = self._inner.transcribe(request)
        return await self._guard(call, ModelCategory.SPEECH_STT, request)

    async def synthesize(self, request: SpeechSynthesizeRequest) -> SpeechSynthesizeResponse:
        call = self._inner.synthesize(request)
        return await self._guard(call, ModelCategory.SPEECH_TTS, request)

    def synthesize_stream(
        self, request: SpeechSynthesizeRequest
    ) -> AsyncGenerator[SpeechAudioChunk]:
        return self._recorder.guard_stream(
            self._inner.synthesize_stream(request),
            target=target_of(ModelCategory.SPEECH_TTS, request),
            watch=_watch_tts,
        )

    async def parse_document(self, request: DocumentParseRequest) -> DocumentParseResponse:
        call = self._inner.parse_document(request)
        return await self._guard(call, ModelCategory.OCR_DOC, request)

    async def submit_document_parse_job(
        self, runner: DocJobSubmitter, request: DocumentParseJobRequest
    ) -> DocumentParseJobHandle:
        """作业编排不在网关里（doc_jobs），由门面把它交进来一起包。"""
        return await self._guard(runner.submit(request), ModelCategory.OCR_DOC, request)

    async def submit_media_job(self, request: MediaJobSubmitRequest) -> MediaJobHandle:
        call = self._inner.submit_media_job(request)
        return await self._guard(call, ModelCategory.IMAGE_GEN, request)

    async def poll_media_job(self, handle: MediaJobHandle) -> MediaJobHandle:
        return await self._inner.poll_media_job(handle)

    async def issue_realtime_ticket(self, request: RealtimeSessionRequest) -> RealtimeSessionTicket:
        return await self._inner.issue_realtime_ticket(request)
