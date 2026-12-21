"""知识库依赖的外部能力：模型中心、对象存储、任务队列。

生产实现分别是 ModelHubService、S3StorageClient、CeleryTaskQueue；
测试用 tests/helpers/knowledge_fakes.py 里的替身。知识库代码只依赖这里的协议。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.core.storage import ObjectHead, PresignedPost, StoredObjectInfo
from app.model_hub.domain import (
    ChatRequest,
    ChatResponse,
    DocumentParseJobHandle,
    DocumentParseJobRequest,
    DocumentParseJobResult,
    EmbedRequest,
    EmbedResponse,
    RerankRequest,
    RerankResponse,
)
from app.model_hub.schemas import EmbeddingSpaceOut

__all__ = ["FetchedWebPage", "ModelHubPort", "ObjectStorage", "TaskQueue", "WebFetcher"]


@dataclass(frozen=True, slots=True)
class FetchedWebPage:
    final_url: str
    content_type: str
    body: bytes


class WebFetcher(Protocol):
    async def fetch(self, url: str, *, max_bytes: int) -> FetchedWebPage: ...


class ModelHubPort(Protocol):
    async def chat(self, request: ChatRequest) -> ChatResponse: ...

    async def embed(self, request: EmbedRequest) -> EmbedResponse: ...

    async def rerank(self, request: RerankRequest) -> RerankResponse: ...

    async def get_embedding_space(self, space_id: int) -> EmbeddingSpaceOut | None: ...

    async def supports_vision(self, target: str) -> bool: ...

    async def submit_document_parse_job(
        self, request: DocumentParseJobRequest
    ) -> DocumentParseJobHandle: ...

    async def poll_document_parse_job(
        self, handle: DocumentParseJobHandle
    ) -> DocumentParseJobResult: ...


class ObjectStorage(Protocol):
    def presign_post(
        self,
        key: str,
        *,
        max_bytes: int,
        content_type: str | None = None,
        expires_in: int | None = None,
    ) -> PresignedPost: ...

    async def head_object(self, key: str) -> ObjectHead | None: ...

    async def get_bytes(self, key: str) -> bytes:
        """对象不存在时抛 app.core.storage.ObjectNotFoundError；其余异常按存储暂时不可用处理。"""
        ...

    async def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> StoredObjectInfo: ...

    async def delete_object(self, key: str) -> None: ...

    async def delete_prefix(self, prefix: str) -> int: ...


class TaskQueue(Protocol):
    async def send(
        self,
        name: str,
        args: Sequence[str | int] = (),
        *,
        countdown: float | None = None,
    ) -> bool:
        """按任务名投递，返回是否投递成功。失败时实现自己记日志、不抛错：巡检会补投。"""
        ...
