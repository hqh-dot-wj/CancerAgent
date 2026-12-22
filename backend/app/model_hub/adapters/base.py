"""协议驱动抽象端口、动态鉴权/Azure 路径解析、上游错误归类、TTFT 超时守护与流式工具拼接状态机。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from urllib.parse import quote

import httpx

from app.core.http_client import (
    HttpClientPool,
    MTLSConfig,
    ResilientHttpClient,
    RetryPolicy,
    UpstreamServiceError,
)
from app.core.http_safety import HostResolver, IPNetwork
from app.core.utils.json_util import dumps_bytes, loads
from app.model_hub.adapters.auth import (
    OAuth2TokenCache,
    build_static_auth_headers,
    default_oauth2_token_cache,
    resolve_dynamic_auth_headers,
)
from app.model_hub.domain.enums import (
    AsyncJobStatus,
    AuthType,
    DialectKind,
    EmbedInputKind,
    ProtocolKind,
)
from app.model_hub.domain.exceptions import (
    ContentFilteredError,
    ContextLengthExceededError,
    ModelCredentialError,
    ModelGatewayError,
    ModelRateLimitedError,
    ModelUpstreamUnavailableError,
    UpstreamModelNotFoundError,
)
from app.model_hub.domain.ir import (
    ChatRequest,
    ChatStreamEvent,
    RerankItem,
    TokenUsage,
    ToolCallPart,
)
from app.model_hub.domain.multimodal_ir import (
    DocumentParseRequest,
    MediaJobSubmitRequest,
    ModerationRequest,
    ParsedPageBlock,
    SpeechSegment,
    SpeechSynthesizeRequest,
    SpeechTranscribeRequest,
)


@dataclass(frozen=True, slots=True)
class UpstreamConnection:
    """单次物理上游调用连接参数（隔离数据库 ORM，统一承载静态/动态鉴权与 Azure/自定义路由参数）。"""

    provider_id: str
    model_name: str
    protocol: ProtocolKind
    dialect: DialectKind
    base_url: str
    rerank_url: str | None = None
    auth_type: AuthType = AuthType.BEARER
    api_key: str | None = None
    custom_headers: dict[str, str] = field(default_factory=dict)
    api_options: dict[str, Any] = field(default_factory=dict)
    proxy_url: str | None = None
    allow_private: bool = False
    allowed_hosts: tuple[str, ...] | None = None
    allowed_cidrs: tuple[IPNetwork, ...] | None = None
    require_explicit_cidr: bool = False
    mtls: MTLSConfig | None = None
    ttft_timeout_seconds: float = 15.0
    idle_timeout_seconds: float = 20.0
    total_timeout_seconds: float = 180.0
    resolver: HostResolver | None = None
    transport: httpx.AsyncBaseTransport | None = None
    http_client_pool: HttpClientPool | None = None
    oauth_cache: OAuth2TokenCache = default_oauth2_token_cache

    def resolve_endpoint_path(self, default_path: str) -> str:
        """统一解析请求子路径：支持自定义 endpoint_path 及 Azure deployment + api-version。"""
        override_path = self.api_options.get("endpoint_path")
        if isinstance(override_path, str) and override_path.strip():
            base_path = override_path.strip()
        elif self.protocol == ProtocolKind.AZURE_OPENAI:
            deployment = quote(
                str(self.api_options.get("deployment") or self.model_name).strip(),
                safe="-_.",
            )
            clean_sub = default_path if default_path.startswith("/") else f"/{default_path}"
            base_path = f"/deployments/{deployment}{clean_sub}"
        else:
            base_path = default_path

        api_ver = self.api_options.get("api_version")
        if self.protocol == ProtocolKind.AZURE_OPENAI and not api_ver:
            api_ver = "2025-03-01-preview"
        if isinstance(api_ver, str) and api_ver.strip():
            sep = "&" if "?" in base_path else "?"
            return f"{base_path}{sep}api-version={quote(api_ver.strip(), safe='-_')}"
        return base_path

    def resolve_full_url(self, url_or_path: str) -> str:
        if url_or_path.startswith(("http://", "https://")) or not self.base_url:
            return url_or_path
        return f"{self.base_url.rstrip('/')}/{url_or_path.lstrip('/')}"

    async def prepare_dynamic_headers(
        self,
        method: str,
        url_or_path: str,
        *,
        json_body: Any = None,
        raw_body: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """当鉴权类型为 AWS SigV4 或动态 OAuth2 时，在发包前计算动态签名头或刷新短期 Token。"""
        merged: dict[str, str] = dict(extra_headers or {})
        if self.auth_type not in {AuthType.AWS_SIGV4, AuthType.OAUTH2_CLIENT_CREDENTIALS}:
            return merged

        payload = (
            raw_body
            if raw_body is not None
            else (dumps_bytes(json_body) if json_body is not None else b"")
        )
        pooled_client = (
            self.http_client_pool.get_client(
                proxy_url=self.proxy_url,
                mtls=self.mtls,
                allow_private=self.allow_private,
            )
            if self.transport is None and self.http_client_pool is not None
            else None
        )
        dyn = await resolve_dynamic_auth_headers(
            auth_type=self.auth_type,
            api_key=self.api_key,
            method=method,
            full_url=self.resolve_full_url(url_or_path),
            body_bytes=payload,
            allow_private=self.allow_private,
            allowed_hosts=self.allowed_hosts,
            allowed_cidrs=self.allowed_cidrs,
            require_explicit_cidr=self.require_explicit_cidr,
            proxy_url=self.proxy_url,
            resolver=self.resolver,
            transport=self.transport,
            http_client=pooled_client,
            oauth_cache=self.oauth_cache,
        )
        merged.update(dyn)
        return merged

    def create_http_client(self, *, max_attempts: int = 1) -> ResilientHttpClient:
        """构造单次驱动执行客户端（自动复用应用级连接池，重试与切 Key 由执行内核控制）。"""
        pooled_client = (
            self.http_client_pool.get_client(
                proxy_url=self.proxy_url,
                mtls=self.mtls,
                allow_private=self.allow_private,
            )
            if self.transport is None and self.http_client_pool is not None
            else None
        )
        return ResilientHttpClient(
            service_name=f"provider:{self.provider_id}",
            base_url=self.base_url,
            proxy_url=self.proxy_url,
            allow_private=self.allow_private,
            allowed_domains=self.allowed_hosts,
            allowed_cidrs=self.allowed_cidrs,
            require_explicit_cidr=self.require_explicit_cidr,
            timeout_seconds=self.total_timeout_seconds,
            connect_timeout_seconds=min(5.0, self.ttft_timeout_seconds),
            retry_policy=RetryPolicy(max_attempts=max_attempts, base_delay_seconds=0.3),
            mtls=self.mtls,
            default_headers=build_auth_headers(self),
            resolver=self.resolver,
            transport=self.transport,
            http_client=pooled_client,
        )


# --- 各管道驱动返回的未附加路由轨迹的原始结果对象 ---


@dataclass(frozen=True, slots=True)
class RawChatResult:
    parts: tuple[Any, ...]
    finish_reason: Literal["stop", "tool_calls", "length", "content_filter", "unknown"]
    usage: TokenUsage
    ttft_ms: float | None = None
    upstream_response_id: str | None = None


@dataclass(frozen=True, slots=True)
class RawEmbedResult:
    vectors: tuple[tuple[float, ...], ...]
    usage: TokenUsage


@dataclass(frozen=True, slots=True)
class RawRerankResult:
    items: tuple[RerankItem, ...]
    usage: TokenUsage


@dataclass(frozen=True, slots=True)
class RawModerationResult:
    flagged: bool
    categories: dict[str, bool]
    category_scores: dict[str, float]
    usage: TokenUsage


@dataclass(frozen=True, slots=True)
class RawTranscribeResult:
    text: str
    duration_seconds: float
    language: str | None
    segments: tuple[SpeechSegment, ...]
    usage: TokenUsage


@dataclass(frozen=True, slots=True)
class RawAudioChunk:
    audio_bytes: bytes
    content_type: str


@dataclass(frozen=True, slots=True)
class RawDocumentParseResult:
    markdown: str
    page_count: int
    pages: tuple[ParsedPageBlock, ...]
    extracted_images: dict[str, bytes]
    usage: TokenUsage


@dataclass(frozen=True, slots=True)
class RawMediaOutputItem:
    b64_data: str | None = None
    temp_url: str | None = None
    mime_type: str = "image/png"


@dataclass(frozen=True, slots=True)
class RawMediaJobState:
    status: AsyncJobStatus
    upstream_job_id: str | None = None
    items: tuple[RawMediaOutputItem, ...] = ()
    error_detail: str | None = None
    usage: TokenUsage = field(default_factory=TokenUsage)


# --- 全类型协议驱动抽象接口（Ports） ---


class ChatProtocolDriver(Protocol):
    async def complete(self, conn: UpstreamConnection, request: ChatRequest) -> RawChatResult: ...
    def stream(
        self, conn: UpstreamConnection, request: ChatRequest
    ) -> AsyncIterator[ChatStreamEvent | RawChatResult]: ...


class EmbedProtocolDriver(Protocol):
    async def embed(
        self,
        conn: UpstreamConnection,
        texts: Sequence[str],
        *,
        dims: int | None,
        input_kind: EmbedInputKind,
    ) -> RawEmbedResult: ...


class RerankProtocolDriver(Protocol):
    async def rerank(
        self,
        conn: UpstreamConnection,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None,
    ) -> RawRerankResult: ...


class ModerationProtocolDriver(Protocol):
    async def moderate(
        self,
        conn: UpstreamConnection,
        request: ModerationRequest,
    ) -> RawModerationResult: ...


class SpeechSTTProtocolDriver(Protocol):
    async def transcribe(
        self,
        conn: UpstreamConnection,
        request: SpeechTranscribeRequest,
    ) -> RawTranscribeResult: ...


class SpeechTTSProtocolDriver(Protocol):
    def synthesize_stream(
        self,
        conn: UpstreamConnection,
        request: SpeechSynthesizeRequest,
    ) -> AsyncIterator[RawAudioChunk]: ...


class DocumentParseProtocolDriver(Protocol):
    async def parse_document(
        self,
        conn: UpstreamConnection,
        request: DocumentParseRequest,
    ) -> RawDocumentParseResult: ...


class MediaJobProtocolDriver(Protocol):
    async def submit(
        self,
        conn: UpstreamConnection,
        request: MediaJobSubmitRequest,
    ) -> RawMediaJobState: ...

    async def poll(
        self,
        conn: UpstreamConnection,
        upstream_job_id: str,
    ) -> RawMediaJobState: ...


def build_auth_headers(conn: UpstreamConnection) -> dict[str, str]:
    """构造静态鉴权请求头（动态鉴权由 conn.prepare_dynamic_headers 在发包前注入）。"""
    return build_static_auth_headers(conn.auth_type, conn.api_key, conn.custom_headers)


_QUOTA_EXHAUSTED_KEYWORDS = (
    "insufficient_quota",
    "insufficient balance",
    "arrearage",
    "quota exceeded",
    "credit balance is too low",
    "balance_not_enough",
)
_CONTEXT_EXCEEDED_KEYWORDS = (
    "context_length_exceeded",
    "maximum context length",
    "prompt is too long",
    "input length",
    "token limit",
    "exceeds the maximum",
)
_CONTENT_FILTER_KEYWORDS = (
    "content_filter",
    "datainspectionfailed",
    "inappropriate content",
    "safety",
    "content policy",
    "sensitive",
)


logger = logging.getLogger("app.model_hub.adapters")


def classify_upstream_http_error(
    status_code: int,
    body_bytes: bytes,
    *,
    retry_after_header: str | None = None,
) -> ModelGatewayError:
    """将各厂商异构 HTTP 错误响应精准映射为平台标准领域异常，并剥离对外回显的上游响应体。"""
    text = body_bytes.decode("utf-8", errors="replace")[:1000]
    lowered = text.lower()
    snippet = text[:300]
    logger.warning("Upstream returned HTTP %d (snippet=%r)", status_code, snippet)

    if status_code == 402 or any(kw in lowered for kw in _QUOTA_EXHAUSTED_KEYWORDS):
        return ModelCredentialError(
            f"上游账户额度不足或欠费 (HTTP {status_code})",
            exhausted=True,
            upstream_detail=snippet,
        )

    if status_code in {401, 403}:
        return ModelCredentialError(
            f"上游凭据鉴权失败 (HTTP {status_code})",
            exhausted=False,
            upstream_detail=snippet,
        )

    if status_code == 429:
        retry_after = 15.0
        if retry_after_header:
            with contextlib.suppress(ValueError):
                retry_after = max(1.0, float(retry_after_header.strip()))
        return ModelRateLimitedError(
            "上游速率限制 (HTTP 429)",
            retry_after_seconds=retry_after,
            upstream_detail=snippet,
        )

    if UpstreamModelNotFoundError.matches(status_code, lowered):
        detail = f"上游没有这个模型 (HTTP {status_code})"
        return UpstreamModelNotFoundError(detail, upstream_detail=snippet)

    if status_code in {400, 413, 422}:
        if any(kw in lowered for kw in _CONTEXT_EXCEEDED_KEYWORDS):
            return ContextLengthExceededError(f"超出模型上下文长度限制 (HTTP {status_code})")
        if any(kw in lowered for kw in _CONTENT_FILTER_KEYWORDS):
            return ContentFilteredError(f"触发上游内容安全策略拦截 (HTTP {status_code})")
        return ModelGatewayError(
            status_code=400,
            code="MODEL_BAD_REQUEST",
            title="上游模型拒绝请求参数",
            detail=f"上游拒绝请求参数 (HTTP {status_code})",
            upstream_detail=snippet,
        )

    return ModelUpstreamUnavailableError(
        f"上游返回异常状态码 HTTP {status_code}",
        upstream_detail=snippet,
        request_possibly_sent=status_code in {500, 502, 504},
    )


def map_client_exception(exc: Exception) -> ModelGatewayError:
    if isinstance(exc, ModelGatewayError):
        return exc
    if isinstance(exc, UpstreamServiceError):
        if exc.upstream_status is not None and exc.upstream_status >= 400:
            return classify_upstream_http_error(
                exc.upstream_status,
                exc.upstream_body,
                retry_after_header=exc.retry_after_header,
            )
        return ModelUpstreamUnavailableError(
            exc.detail or exc.title,
            code=exc.code,
            request_possibly_sent=exc.code == "UPSTREAM_TIMEOUT",
        )
    return ModelUpstreamUnavailableError(f"上游通信异常: {type(exc).__name__}")


@dataclass(slots=True)
class _ToolBuffer:
    call_id: str = ""
    name: str = ""
    args_chunks: list[str] = field(default_factory=list)
    thought_signature: str | None = None


class ToolCallStreamAccumulator:
    """按流式下标拼接碎片化的工具调用参数 JSON。"""

    def __init__(self) -> None:
        self._buffers: dict[int, _ToolBuffer] = {}

    def feed(
        self,
        index: int,
        *,
        call_id: str | None = None,
        name: str | None = None,
        arguments_delta: str | None = None,
        thought_signature: str | None = None,
    ) -> None:
        buf = self._buffers.setdefault(index, _ToolBuffer())
        if call_id:
            buf.call_id = call_id
        if name:
            buf.name = name
        if arguments_delta:
            buf.args_chunks.append(arguments_delta)
        if thought_signature:
            buf.thought_signature = thought_signature

    def finalize(self) -> tuple[ToolCallPart, ...]:
        completed: list[ToolCallPart] = []
        for idx in sorted(self._buffers):
            buf = self._buffers[idx]
            raw_args = "".join(buf.args_chunks).strip() or "{}"
            try:
                loads(raw_args)
            except Exception:
                raw_args = json.dumps({"_raw_arguments": raw_args}, ensure_ascii=False)
            completed.append(
                ToolCallPart(
                    id=buf.call_id or f"call_{idx}",
                    name=buf.name or "unknown_tool",
                    arguments_json=raw_args,
                    thought_signature=buf.thought_signature,
                )
            )
        return tuple(completed)


async def enforce_ttft_and_idle_timeout[T](
    stream: AsyncIterator[T],
    *,
    ttft_timeout_seconds: float,
    idle_timeout_seconds: float,
) -> AsyncIterator[T]:
    """对上游流式迭代器分别施加 TTFT 首包超时与分片间空闲超时守护。"""
    iterator = stream.__aiter__()
    first_chunk = True
    while True:
        timeout = ttft_timeout_seconds if first_chunk else idle_timeout_seconds
        try:
            item = await asyncio.wait_for(iterator.__anext__(), timeout=timeout)
        except StopAsyncIteration:
            break
        except TimeoutError as exc:
            code = "MODEL_TTFT_TIMEOUT" if first_chunk else "MODEL_STREAM_IDLE_TIMEOUT"
            label = "首字响应超时" if first_chunk else "流式分片空闲超时"
            raise ModelUpstreamUnavailableError(
                f"上游模型{label}（>{timeout:.1f}s）",
                code=code,
            ) from exc
        first_chunk = False
        yield item
