"""知识库依赖的外部能力：模型中心、对象存储、任务队列。

生产实现分别是 ModelHubService、S3StorageClient、CeleryTaskQueue；
测试用 tests/helpers/knowledge_fakes.py 里的替身。知识库代码只依赖这里的协议。

用量（knowledge-admin-v2.md 第 3.1、3.7 节）：ModelHubService.usage 是模型中心的用量子门面，
本身不判权限；知识库的接口挂知识库守卫后，按 kb_id（可加 document_id、purpose）查。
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
from app.model_hub.domain.usage import UsageGroupBy, UsageQuery
from app.model_hub.schemas import EmbeddingSpaceOut
from app.model_hub.schemas.usage import UsageGroupsOut, UsageSummaryOut

__all__ = [
    "FetchedWebPage",
    "ModelHubPort",
    "ObjectStorage",
    "TaskQueue",
    "UsageReader",
    "WebFetcher",
]


@dataclass(frozen=True, slots=True)
class FetchedWebPage:
    final_url: str
    content_type: str
    body: bytes


class WebFetcher(Protocol):
    async def fetch(self, url: str, *, max_bytes: int) -> FetchedWebPage: ...


class UsageReader(Protocol):
    """模型中心用量子门面（ModelHubUsage）里知识库用到的两个查询。"""

    async def summary(self, query: UsageQuery) -> UsageSummaryOut: ...

    async def groups(
        self, query: UsageQuery, *, group_by: UsageGroupBy, limit: int
    ) -> UsageGroupsOut: ...


class ModelHubPort(Protocol):
    @property
    def usage(self) -> UsageReader: ...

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

    def presign_get_url(
        self, key: str, *, expires_in: int | None = None, filename: str | None = None
    ) -> str:
        """下载原文件的预签名地址（按浏览器可达的对外地址生成）；filename 是浏览器保存用的名字。"""
        ...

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
