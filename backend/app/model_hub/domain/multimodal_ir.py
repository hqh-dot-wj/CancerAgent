"""多模态异构管道契约（安全审核 / 语音二进制流 / 版面 OCR / 异步媒体作业 / 实时会话）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from app.model_hub.domain.enums import AsyncJobStatus, ProtocolKind
from app.model_hub.domain.ir import AttributionContext, RouteDecisionTrace, TokenUsage


# --- 1. 内容安全审核（Moderation / Guardrails） ---
@dataclass(frozen=True, slots=True)
class ModerationRequest:
    model_or_route: str
    text: str
    image_storage_key: str | None = None
    image_base64: str | None = None
    image_mime_type: str = "image/png"
    fallback_models: tuple[str, ...] = ()
    attribution: AttributionContext = field(default_factory=AttributionContext)


@dataclass(frozen=True, slots=True)
class ModerationResponse:
    flagged: bool
    categories: dict[str, bool]
    category_scores: dict[str, float]
    usage: TokenUsage
    cost_cny: float
    latency_ms: float
    route_trace: RouteDecisionTrace


# --- 2. 语音识别（STT / Multipart Binary Upload）与语音合成（TTS / Chunked Audio Stream） ---
@dataclass(frozen=True, slots=True)
class SpeechSegment:
    start_sec: float
    end_sec: float
    text: str


@dataclass(frozen=True, slots=True)
class SpeechTranscribeRequest:
    model_or_route: str
    audio_bytes: bytes
    filename: str = "audio.wav"
    mime_type: str = "audio/wav"
    language: str | None = None
    prompt: str | None = None
    fallback_models: tuple[str, ...] = ()
    attribution: AttributionContext = field(default_factory=AttributionContext)


@dataclass(frozen=True, slots=True)
class SpeechTranscribeResponse:
    text: str
    duration_seconds: float
    language: str | None
    segments: tuple[SpeechSegment, ...]
    usage: TokenUsage
    cost_cny: float
    latency_ms: float
    route_trace: RouteDecisionTrace


AudioFormat = Literal["mp3", "wav", "pcm", "opus"]


@dataclass(frozen=True, slots=True)
class SpeechSynthesizeRequest:
    model_or_route: str
    text: str
    voice: str = "alloy"
    response_format: AudioFormat = "mp3"
    speed: float = 1.0
    fallback_models: tuple[str, ...] = ()
    attribution: AttributionContext = field(default_factory=AttributionContext)


@dataclass(frozen=True, slots=True)
class SpeechAudioChunk:
    """流式语音合成二进制音频分片（不经 JSON 包装，直推前端播放器）。"""

    audio_bytes: bytes
    content_type: str
    is_final: bool = False
    route_trace: RouteDecisionTrace | None = None


@dataclass(frozen=True, slots=True)
class SpeechSynthesizeResponse:
    audio_bytes: bytes
    content_type: str
    usage: TokenUsage
    cost_cny: float
    latency_ms: float
    route_trace: RouteDecisionTrace


# --- 3. 版面文档解析 / 视觉 OCR（供知识库入库与多模态附件抽取直接复用） ---
@dataclass(frozen=True, slots=True)
class ParsedPageBlock:
    page_number: int
    markdown: str


@dataclass(frozen=True, slots=True)
class DocumentParseRequest:
    model_or_route: str
    file_bytes: bytes
    filename: str = "document.pdf"
    mime_type: str = "application/pdf"
    fallback_models: tuple[str, ...] = ()
    attribution: AttributionContext = field(default_factory=AttributionContext)


@dataclass(frozen=True, slots=True)
class DocumentParseResponse:
    markdown: str
    page_count: int
    pages: tuple[ParsedPageBlock, ...]
    extracted_images: dict[str, bytes]
    usage: TokenUsage
    cost_cny: float
    latency_ms: float
    route_trace: RouteDecisionTrace


# --- 4. 异步/同步统一媒体生成作业管道（含厂商过期临时 URL 自动转存本平台内网 S3） ---
@dataclass(frozen=True, slots=True)
class StoredMediaArtifact:
    """已从上游临时 URL 或 Base64 安全拉取并持久化至平台自有对象存储的媒体资产。"""

    storage_key: str
    mime_type: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class MediaJobSubmitRequest:
    model_or_route: str
    prompt: str
    size: str = "1024x1024"
    n: int = 1
    extra_params: dict[str, Any] = field(default_factory=dict)
    fallback_models: tuple[str, ...] = ()
    attribution: AttributionContext = field(default_factory=AttributionContext)


@dataclass(frozen=True, slots=True)
class MediaJobHandle:
    """统一媒体生成作业句柄（兼容同步直出与异步 task_id 轮询两种上游模型）。"""

    provider_id: str
    model_id: str
    model_name: str
    protocol: ProtocolKind
    credential_id: str | None
    endpoint_url: str
    status: AsyncJobStatus
    upstream_job_id: str | None = None
    artifacts: tuple[StoredMediaArtifact, ...] = ()
    error_detail: str | None = None
    usage: TokenUsage = field(default_factory=TokenUsage)
    cost_cny: float = 0.0
    latency_ms: float = 0.0
    route_trace: RouteDecisionTrace | None = None
    attribution: AttributionContext = field(default_factory=AttributionContext)


# --- 5. 全双工实时语音/多模态会话建连票据（WebSocket / WebRTC Realtime API） ---
@dataclass(frozen=True, slots=True)
class RealtimeSessionRequest:
    model_or_route: str
    voice: str = "alloy"
    instructions: str | None = None
    modalities: tuple[str, ...] = ("text", "audio")
    delivery_mode: Literal["client_ephemeral", "server_proxy"] = "client_ephemeral"
    attribution: AttributionContext = field(default_factory=AttributionContext)


@dataclass(frozen=True, slots=True)
class RealtimeSessionTicket:
    """由网关经过主权与限流校验后签发的实时双向流连接票据。"""

    ws_url: str
    protocol: ProtocolKind
    model_name: str
    headers: dict[str, str]
    expires_at_epoch: int
    route_trace: RouteDecisionTrace
    is_ephemeral: bool = True
