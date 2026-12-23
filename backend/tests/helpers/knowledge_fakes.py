"""知识库测试替身：模型中心、对象存储、任务队列（docs/design/knowledge-v1.md 第 16 节）。

- FakeModelHub：向量按字的一元、二元组做特征哈希，字面越接近余弦距离越小，检索测试能排出名次；
  每个空间按 model_id 加盐，不同空间的向量互不相同（模拟换了模型）。
  chat 默认回一条固定的图片描述；要按请求回包或抛异常的测试传 chat_handler，
  回包用 chat_response 造。每次调用的计量归属按调用顺序记进 attributions（第 1.3 节）。
  用量子门面是 FakeUsage：返回预设的合计与分组，按调用顺序记下查询（knowledge-admin-v2.md 3.1 节）。
  运行时（agent-v1.md 第 21 节）另加了流式和结构化输出：chat_stream 把 chat_handler 的回包切成事件，
  请求也记进 chat_calls 和 stream_calls；结构化输出的回包用 json_response 造，
  structured_handler 按请求里的 JSON Schema 回一个合法的对象。
- FakeObjectStorage：内存字典；upload() 模拟浏览器直传，presign_get_url 记下签过的键。
- RecordingTaskQueue：只记录投递，不执行；测试自己决定何时跑哪个阶段。
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import count
from typing import Any
from urllib.parse import quote

from app.core.storage import ObjectHead, ObjectNotFoundError, PresignedPost, StoredObjectInfo
from app.knowledge.errors import file_too_large, web_fetch_failed
from app.knowledge.ports import FetchedWebPage
from app.knowledge.text.normalize import fold
from app.model_hub.domain import (
    AsyncJobStatus,
    AttributionContext,
    CanonicalMessage,
    ChatRequest,
    ChatResponse,
    ChatStreamEvent,
    DocumentParseJobHandle,
    DocumentParseJobRequest,
    DocumentParseJobResult,
    EmbedRequest,
    EmbedResponse,
    LayoutKind,
    ModelGatewayError,
    ParsedLayoutBlock,
    ProtocolKind,
    RerankItem,
    RerankRequest,
    RerankResponse,
    RouteDecisionTrace,
    TokenUsage,
)
from app.model_hub.domain.usage import UsageGroupBy, UsageQuery
from app.model_hub.schemas import EmbeddingSpaceOut
from app.model_hub.schemas.usage import (
    UsageGroupRowOut,
    UsageGroupsOut,
    UsageSummaryOut,
    UsageTotalsOut,
)

DEFAULT_DIMS = 32


def hashed_embedding(text: str, dims: int, *, salt: str = "") -> tuple[float, ...]:
    """确定性的单位向量：同样的文本、同样的盐，永远得到同样的向量。"""
    folded = fold(text)
    grams = [ch for ch in folded if not ch.isspace()]
    grams += [folded[i : i + 2] for i in range(len(folded) - 1) if " " not in folded[i : i + 2]]
    values = [0.0] * dims
    for gram in grams:
        digest = hashlib.sha256((salt + "\x00" + gram).encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % dims
        values[index] += 1.0 if digest[4] & 1 else -1.0
    norm = math.sqrt(sum(value * value for value in values))
    if norm == 0:
        values[0], norm = 1.0, 1.0
    return tuple(value / norm for value in values)


def overlap_score(query: str, document: str) -> float:
    """默认的重排分：查询里的字有多少出现在文档里，取值 0–1。"""
    chars = {ch for ch in fold(query) if not ch.isspace()}
    if not chars:
        return 0.0
    doc = fold(document)
    return sum(1 for ch in chars if ch in doc) / len(chars)


def _trace(target: str) -> RouteDecisionTrace:
    return RouteDecisionTrace(
        requested_target=target,
        resolved_model_id="fake-model",
        resolved_model_name=target,
        provider_id="fake-provider",
        credential_id=None,
        endpoint_url="https://model.test",
    )


def _default_ocr(request: DocumentParseJobRequest) -> tuple[ParsedLayoutBlock, ...]:
    """每个作业一页正文；要按页出结果的测试自己传 ocr_handler。"""
    return (ParsedLayoutBlock(page_index=0, kind=LayoutKind.TEXT, text=f"OCR:{request.filename}"),)


def chat_response(
    text: str,
    *,
    model: str = "fake-vision",
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_cny: float = 0.0,
) -> ChatResponse:
    """一条对话回包：model 是 route_trace 里实际命中的模型名。"""
    return ChatResponse(
        message=CanonicalMessage.assistant_text(text),
        finish_reason="stop",
        usage=TokenUsage(input_tokens=tokens_in, output_tokens=tokens_out),
        cost_cny=cost_cny,
        latency_ms=1.0,
        ttft_ms=None,
        route_trace=_trace(model),
    )


DEFAULT_CHAT_REPLY = '{"kind": "photo", "title": "示例图片", "content": "一张示例图片。"}'


def _default_chat(request: ChatRequest) -> ChatResponse:
    return chat_response(DEFAULT_CHAT_REPLY, model=request.model_or_route)


def json_response(
    value: Any,
    *,
    model: str = "fake-llm",
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_cny: float = 0.0,
    fenced: bool = False,
) -> ChatResponse:
    """结构化输出的回包：value 按 JSON（不转义中文）写进正文。

    fenced 为真时包上 ```json 围栏：退回 JSON 模式的模型常这样写，网关只在非流式时剥掉。
    """
    text = json.dumps(value, ensure_ascii=False)
    if fenced:
        text = f"```json\n{text}\n```"
    return chat_response(
        text, model=model, tokens_in=tokens_in, tokens_out=tokens_out, cost_cny=cost_cny
    )


def schema_example(schema: Mapping[str, Any]) -> Any:
    """JSON Schema 的一个最小合法值：有枚举取第一项，可为 null 的取 null，对象逐个属性造。"""
    if schema.get("enum"):
        return schema["enum"][0]
    declared = schema.get("type")
    types = declared if isinstance(declared, list) else [declared]
    if "null" in types:
        return None
    first = types[0]
    if first == "object":
        properties: Mapping[str, Any] = schema.get("properties", {})
        return {name: schema_example(sub) for name, sub in properties.items()}
    if first == "array":
        return []
    return {"string": "", "number": 0, "integer": 0, "boolean": False}.get(first)


def structured_handler(
    values: Mapping[str, Any] | None = None, *, model: str = "fake-llm"
) -> Callable[[ChatRequest], ChatResponse]:
    """按请求的 response_format.json_schema 回一个合法的 JSON 对象，values 覆盖其中的字段。

    请求没带 schema 时只回 values。模拟严格遵守结构化输出的模型。
    """

    def handle(request: ChatRequest) -> ChatResponse:
        schema = request.response_format.json_schema
        example = schema_example(schema) if schema else {}
        base = example if isinstance(example, dict) else {}
        return json_response({**base, **(values or {})}, model=model)

    return handle


def _pieces(text: str, size: int) -> list[str]:
    step = max(1, size)
    return [text[start : start + step] for start in range(0, len(text), step)]


def usage_totals(**values: float) -> UsageTotalsOut:
    """造一份合计：没给的计数都是 0。"""
    base: dict[str, float] = {
        "calls": 0,
        "failed_calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cached_input_tokens": 0,
        "cost_cny": 0.0,
    }
    return UsageTotalsOut.model_validate(base | values)


@dataclass
class FakeUsage:
    """模型中心用量子门面的替身。groups 按 group_by 取 rows 里预设的行，截到 limit。"""

    totals: UsageTotalsOut = field(default_factory=usage_totals)
    rows: dict[UsageGroupBy, list[UsageGroupRowOut]] = field(default_factory=dict)
    queries: list[UsageQuery] = field(default_factory=list)

    async def summary(self, query: UsageQuery) -> UsageSummaryOut:
        self.queries.append(query)
        return UsageSummaryOut(**self.totals.model_dump(), since=query.since, until=query.until)

    async def groups(
        self, query: UsageQuery, *, group_by: UsageGroupBy, limit: int
    ) -> UsageGroupsOut:
        self.queries.append(query)
        items = list(self.rows.get(group_by, []))[:limit]
        return UsageGroupsOut(group_by=group_by, items=items, others=None)


@dataclass
class FakeModelHub:
    spaces: dict[int, EmbeddingSpaceOut] = field(default_factory=dict)
    embed_calls: list[EmbedRequest] = field(default_factory=list)
    rerank_calls: list[RerankRequest] = field(default_factory=list)
    parse_submissions: list[DocumentParseJobRequest] = field(default_factory=list)
    fail_embed_spaces: set[int] = field(default_factory=set)
    rerank_error: Exception | None = None
    rerank_scorer: Callable[[str, str], float] = overlap_score
    ocr_handler: Callable[[DocumentParseJobRequest], tuple[ParsedLayoutBlock, ...]] = _default_ocr
    ocr_polls_before_done: int = 0  # 轮询几次之后才成功；0 表示第一次轮询就成功
    ocr_fail: bool = False
    vision_targets: set[str] = field(default_factory=set)  # supports_vision 认作能看图的目标
    chat_calls: list[ChatRequest] = field(default_factory=list)
    # 按请求回包；要模拟失败时直接抛异常（如 ModelRateLimitedError）
    chat_handler: Callable[[ChatRequest], ChatResponse] = _default_chat
    # (调用类别, 归属)：类别是 embed、rerank、chat、ocr，测试按调用点断言用途、库、文档
    attributions: list[tuple[str, AttributionContext]] = field(default_factory=list)
    usage: FakeUsage = field(default_factory=FakeUsage)
    _jobs: dict[str, tuple[DocumentParseJobRequest, int]] = field(default_factory=dict)
    _ids: count[int] = field(default_factory=lambda: count(1))
    # 以下是流式输出（运行时用）：流式的请求另记一份；回包的正文按 stream_chunk_chars 切段
    stream_calls: list[ChatRequest] = field(default_factory=list)
    stream_chunk_chars: int = 4
    # (n, 异常)：发完 n 段正文后抛出，模拟流到一半断开；n 为 0 时一段正文都还没发
    stream_failure: tuple[int, Exception] | None = None

    def add_space(
        self,
        space_id: int,
        *,
        dims: int = DEFAULT_DIMS,
        vector_type: str = "vector",
        model_id: str | None = None,
    ) -> EmbeddingSpaceOut:
        space = EmbeddingSpaceOut(
            id=space_id,
            name=f"space-{space_id}",
            model_id=model_id or f"embed-{space_id}",
            model_version="v1",
            dims=dims,
            input_format="text",
            vector_type=vector_type,
        )
        self.spaces[space_id] = space
        return space

    def vector_for(self, space_id: int, text: str) -> tuple[float, ...]:
        space = self.spaces[space_id]
        return hashed_embedding(text, space.dims, salt=space.model_id)

    async def get_embedding_space(self, space_id: int) -> EmbeddingSpaceOut | None:
        return self.spaces.get(space_id)

    async def supports_vision(self, target: str) -> bool:
        return target in self.vision_targets

    def attributed(self, kind: str | None = None) -> list[AttributionContext]:
        """某一类调用（不传就是全部）的归属，按调用顺序。"""
        return [item for call, item in self.attributions if kind is None or call == kind]

    async def chat(self, request: ChatRequest) -> ChatResponse:
        self.chat_calls.append(request)
        self.attributions.append(("chat", request.attribution))
        return self.chat_handler(request)

    async def chat_stream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
        """流式回包：先按 chat_handler 拿到整条回包，再切成事件。

        顺序是 stream.start、reasoning.delta、text.delta、tool_call.done、stream.end。
        chat_handler 抛的异常在第一个事件之前抛出，同网关的「首包之前失败」。
        """
        self.chat_calls.append(request)
        self.stream_calls.append(request)
        self.attributions.append(("chat", request.attribution))
        response = self.chat_handler(request)
        yield ChatStreamEvent(kind="stream.start", route_trace=response.route_trace)
        for piece in _pieces(response.reasoning_text, self.stream_chunk_chars):
            yield ChatStreamEvent(kind="reasoning.delta", text_delta=piece)
        failure = self.stream_failure
        for index, piece in enumerate(_pieces(response.text, self.stream_chunk_chars)):
            if failure is not None and index >= failure[0]:
                raise failure[1]
            yield ChatStreamEvent(kind="text.delta", text_delta=piece)
        if failure is not None:
            raise failure[1]
        for index, call in enumerate(response.tool_calls):
            yield ChatStreamEvent(kind="tool_call.done", tool_call=call, tool_call_index=index)
        yield ChatStreamEvent(
            kind="stream.end", response=response, route_trace=response.route_trace
        )

    async def embed(self, request: EmbedRequest) -> EmbedResponse:
        self.embed_calls.append(request)
        self.attributions.append(("embed", request.attribution))
        space = self.spaces.get(request.space_id)
        if space is None or request.space_id in self.fail_embed_spaces:
            raise ModelGatewayError(status_code=503, code="FAKE_EMBED_UNAVAILABLE")
        vectors = tuple(self.vector_for(request.space_id, text) for text in request.texts)
        return EmbedResponse(
            space_id=space.id,
            dims=space.dims,
            vectors=vectors,
            usage=TokenUsage(input_tokens=sum(len(text) for text in request.texts)),
            cost_cny=0.0,
            cache_hits=0,
            latency_ms=1.0,
        )

    async def rerank(self, request: RerankRequest) -> RerankResponse:
        self.rerank_calls.append(request)
        self.attributions.append(("rerank", request.attribution))
        if self.rerank_error is not None:
            raise self.rerank_error
        items = [
            RerankItem(index=index, relevance_score=self.rerank_scorer(request.query, document))
            for index, document in enumerate(request.documents)
        ]
        items.sort(key=lambda item: item.relevance_score, reverse=True)
        if request.top_n is not None:
            items = items[: request.top_n]
        return RerankResponse(
            items=tuple(items),
            usage=TokenUsage(),
            cost_cny=0.0,
            latency_ms=1.0,
            route_trace=_trace(request.model_or_route),
        )

    async def submit_document_parse_job(
        self, request: DocumentParseJobRequest
    ) -> DocumentParseJobHandle:
        self.parse_submissions.append(request)
        self.attributions.append(("ocr", request.attribution))
        job_id = f"job-{next(self._ids)}"
        self._jobs[job_id] = (request, 0)
        return DocumentParseJobHandle(
            provider_id="fake-provider",
            model_id="fake-ocr",
            model_name=request.model_or_route,
            protocol=ProtocolKind.BAIDU_DOC_PARSE,
            credential_id=None,
            endpoint_url="https://ocr.test",
            status=AsyncJobStatus.PENDING,
            upstream_job_id=job_id,
            attribution=request.attribution,
        )

    async def poll_document_parse_job(
        self, handle: DocumentParseJobHandle
    ) -> DocumentParseJobResult:
        job_id = handle.upstream_job_id or ""
        request, polls = self._jobs[job_id]
        self._jobs[job_id] = (request, polls + 1)
        if self.ocr_fail:
            failed = replace(handle, status=AsyncJobStatus.FAILED, error_code="FAKE_OCR_FAILED")
            return DocumentParseJobResult(handle=failed)
        if polls < self.ocr_polls_before_done:
            return DocumentParseJobResult(handle=replace(handle, status=AsyncJobStatus.RUNNING))
        blocks = self.ocr_handler(request)
        pages = len({block.page_index for block in blocks}) or 1
        done = replace(handle, status=AsyncJobStatus.SUCCEEDED, page_count=pages)
        return DocumentParseJobResult(handle=done, blocks=blocks)


@dataclass
class StoredObject:
    data: bytes
    content_type: str


@dataclass
class FakeObjectStorage:
    objects: dict[str, StoredObject] = field(default_factory=dict)
    bucket: str = "test-bucket"
    presigned: list[str] = field(default_factory=list)

    def upload(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        """模拟浏览器拿预签名表单直传完成。"""
        self.objects[key] = StoredObject(data, content_type)

    def presign_post(
        self,
        key: str,
        *,
        max_bytes: int,
        content_type: str | None = None,
        expires_in: int | None = None,
    ) -> PresignedPost:
        self.presigned.append(key)
        fields = {"key": key, "x-max-bytes": str(max_bytes)}
        if content_type:
            fields["Content-Type"] = content_type
        return PresignedPost(
            url="https://storage.test/upload", fields=fields, expires_in=expires_in or 900
        )

    def presign_get_url(
        self, key: str, *, expires_in: int | None = None, filename: str | None = None
    ) -> str:
        self.presigned.append(key)
        url = f"https://storage.test/{self.bucket}/{key}?expires={expires_in or 900}"
        return f"{url}&filename={quote(filename, safe='')}" if filename else url

    async def head_object(self, key: str) -> ObjectHead | None:
        stored = self.objects.get(key)
        if stored is None:
            return None
        return ObjectHead(key=key, size_bytes=len(stored.data), content_type=stored.content_type)

    async def get_bytes(self, key: str) -> bytes:
        stored = self.objects.get(key)
        if stored is None:
            raise ObjectNotFoundError(key)
        return stored.data

    async def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> StoredObjectInfo:
        self.objects[key] = StoredObject(data, content_type)
        return StoredObjectInfo(
            bucket=self.bucket,
            key=key,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )

    async def delete_object(self, key: str) -> None:
        self.objects.pop(key, None)

    async def list_keys(self, prefix: str) -> list[str]:
        if not prefix.endswith("/"):
            raise ValueError("前缀必须以 / 结尾")
        return sorted(key for key in self.objects if key.startswith(prefix))

    async def delete_prefix(self, prefix: str) -> int:
        doomed = await self.list_keys(prefix)
        for key in doomed:
            del self.objects[key]
        return len(doomed)


@dataclass(frozen=True)
class SentTask:
    name: str
    args: tuple[str | int, ...]
    countdown: float | None


@dataclass
class RecordingTaskQueue:
    sent: list[SentTask] = field(default_factory=list)
    fail: bool = False  # 为 True 时模拟 broker 不通：不记录，返回 False

    async def send(
        self,
        name: str,
        args: Sequence[str | int] = (),
        *,
        countdown: float | None = None,
    ) -> bool:
        if self.fail:
            return False
        self.sent.append(SentTask(name, tuple(args), countdown))
        return True

    def names(self) -> list[str]:
        return [task.name for task in self.sent]

    def take(self) -> list[SentTask]:
        """取出并清空已投递的任务。"""
        taken, self.sent = self.sent, []
        return taken


@dataclass
class FakeWebFetcher:
    pages: dict[str, FetchedWebPage] = field(default_factory=dict)
    fetched_urls: list[str] = field(default_factory=list)

    def set_html(self, url: str, html: str, *, content_type: str = "text/html") -> None:
        self.pages[url] = FetchedWebPage(
            final_url=url, content_type=content_type, body=html.encode("utf-8")
        )

    async def fetch(self, url: str, *, max_bytes: int) -> FetchedWebPage:
        self.fetched_urls.append(url)
        page = self.pages.get(url)
        if page is None:
            raise web_fetch_failed(f"fake page not registered: {url}")
        if len(page.body) > max_bytes:
            raise file_too_large(max_bytes)
        return page
