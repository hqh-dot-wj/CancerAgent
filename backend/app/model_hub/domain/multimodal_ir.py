"""多模态异构管道契约（安全审核 / 语音二进制流 / 版面 OCR / 异步媒体作业 / 实时会话）。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from app.model_hub.domain.enums import AsyncJobStatus, DataResidency, ProtocolKind, UsagePurpose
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


# --- 6. 文档解析异步作业（百度智能云文档解析等）：结果归一成版面块，供知识库分块 ---
class LayoutKind(StrEnum):
    """归一化后的版面块类型，各家上游的类型名在驱动里映射过来。"""

    TITLE = "title"
    TEXT = "text"
    TABLE = "table"
    FORMULA = "formula"
    CODE = "code"
    CAPTION = "caption"
    IMAGE = "image"
    HEADER = "header"
    FOOTER = "footer"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class ParsedLayoutBlock:
    page_index: int  # 提交文件内的页序号，从 0 开始
    kind: LayoutKind
    text: str  # 表格为 Markdown，图片为图注或空串
    level: int = 0  # 标题层级；上游给不出时为 1
    # 图片块在页面上的位置 (x0, y0, x1, y1)：原点在左上角，按页宽、页高换算成 0–1 的比例。
    # 只有上游同时给了坐标和页面尺寸的图片块才有，其余为 None
    region: tuple[float, float, float, float] | None = None


@dataclass(frozen=True, slots=True)
class DocumentParseJobRequest:
    model_or_route: str
    file_bytes: bytes
    filename: str
    fallback_models: tuple[str, ...] = ()
    attribution: AttributionContext = field(default_factory=AttributionContext)


def _opt_str(value: object) -> str | None:
    return None if value is None else str(value)


def _opt_int(value: object) -> int | None:
    return None if value is None else int(str(value))


def _opt_purpose(value: object) -> UsagePurpose | None:
    """旧句柄没有用途；读到不认识的取值（枚举改名）也按未标注处理，不让轮询失败。"""
    if value is None:
        return None
    try:
        return UsagePurpose(str(value))
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class DocumentParseJobHandle:
    """可落库的作业句柄：只含基本类型与 id，不含任何密钥。"""

    provider_id: str
    model_id: str
    model_name: str
    protocol: ProtocolKind
    credential_id: str | None
    endpoint_url: str
    status: AsyncJobStatus
    upstream_job_id: str | None
    error_code: str | None = None
    error_detail: str | None = None
    page_count: int | None = None
    cost_cny: float = 0.0
    attribution: AttributionContext = field(default_factory=AttributionContext)
    # 提交时调用方请求的原样目标（路由别名或模型 id），终态计量行按它记 requested_target
    requested_target: str | None = None

    def dump(self) -> dict[str, Any]:
        purpose = self.attribution.purpose
        return {
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "model_name": self.model_name,
            "protocol": self.protocol.value,
            "credential_id": self.credential_id,
            "endpoint_url": self.endpoint_url,
            "status": self.status.value,
            "upstream_job_id": self.upstream_job_id,
            "error_code": self.error_code,
            "error_detail": self.error_detail,
            "page_count": self.page_count,
            "cost_cny": self.cost_cny,
            "requested_target": self.requested_target,
            "attribution": {
                "agent_id": self.attribution.agent_id,
                "user_id": self.attribution.user_id,
                "department_id": self.attribution.department_id,
                "max_data_residency": self.attribution.max_data_residency.value,
                "kb_id": self.attribution.kb_id,
                "document_id": self.attribution.document_id,
                "purpose": purpose.value if purpose is not None else None,
            },
        }

    @classmethod
    def load(cls, data: Mapping[str, Any]) -> DocumentParseJobHandle:
        attr = data.get("attribution") or {}
        return cls(
            provider_id=str(data["provider_id"]),
            model_id=str(data["model_id"]),
            model_name=str(data["model_name"]),
            protocol=ProtocolKind(str(data["protocol"])),
            credential_id=_opt_str(data.get("credential_id")),
            endpoint_url=str(data["endpoint_url"]),
            status=AsyncJobStatus(str(data["status"])),
            upstream_job_id=_opt_str(data.get("upstream_job_id")),
            error_code=_opt_str(data.get("error_code")),
            error_detail=_opt_str(data.get("error_detail")),
            page_count=_opt_int(data.get("page_count")),
            cost_cny=float(data.get("cost_cny") or 0.0),
            attribution=AttributionContext(
                agent_id=_opt_str(attr.get("agent_id")),
                user_id=_opt_str(attr.get("user_id")),
                department_id=_opt_str(attr.get("department_id")),
                max_data_residency=DataResidency(
                    str(attr.get("max_data_residency") or DataResidency.DOMESTIC.value)
                ),
                kb_id=_opt_str(attr.get("kb_id")),
                document_id=_opt_str(attr.get("document_id")),
                purpose=_opt_purpose(attr.get("purpose")),
            ),
            requested_target=_opt_str(data.get("requested_target")),
        )


@dataclass(frozen=True, slots=True)
class DocumentParseJobResult:
    handle: DocumentParseJobHandle
    blocks: tuple[ParsedLayoutBlock, ...] = ()  # 只有 SUCCEEDED 时才有
