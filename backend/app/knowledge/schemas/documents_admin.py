"""文档管理的新接口：批量、下载链接、分块列表、标签统计（knowledge-admin-v2.md 第 3.2、3.3 节）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Self

from pydantic import Field, field_validator, model_validator

from app.core.schemas import BaseSchema
from app.knowledge.enums import DocumentBatchAction
from app.knowledge.schemas.documents import DOCUMENT_TAGS_MAX, ensure_utc_datetime

__all__ = [
    "BATCH_DOCUMENTS_MAX",
    "TAG_COUNTS_MAX",
    "ChunkOut",
    "DocumentBatchFailureOut",
    "DocumentBatchIn",
    "DocumentBatchOut",
    "DownloadLinkOut",
    "TagCountOut",
]

BATCH_DOCUMENTS_MAX = 100
TAG_COUNTS_MAX = 200
# 这几个动作要带 tags；set_expires 用 expires_at（null 表示清除有效期）
_TAG_ACTIONS = frozenset({DocumentBatchAction.ADD_TAGS, DocumentBatchAction.REMOVE_TAGS})


class DocumentBatchIn(BaseSchema):
    """tags 按 normalize_document_tags 规范化（服务层做，和单个文档的修改同一套规则）。"""

    document_ids: list[uuid.UUID] = Field(min_length=1, max_length=BATCH_DOCUMENTS_MAX)
    action: DocumentBatchAction
    tags: list[str] | None = Field(default=None, max_length=DOCUMENT_TAGS_MAX)
    expires_at: datetime | None = None

    @field_validator("expires_at")
    @classmethod
    def _utc_expires(cls, value: datetime | None) -> datetime | None:
        return ensure_utc_datetime(value)

    @model_validator(mode="after")
    def _check_params(self) -> Self:
        if self.action in _TAG_ACTIONS and not self.tags:
            raise ValueError("加标签、移除标签要给 tags")
        return self


class DocumentBatchFailureOut(BaseSchema):
    document_id: str
    code: str


class DocumentBatchOut(BaseSchema):
    """部分文档不满足条件时记进 failed，不让整批失败。"""

    succeeded: list[str]
    failed: list[DocumentBatchFailureOut]


class DownloadLinkOut(BaseSchema):
    """预签名的下载地址：浏览器直接打开，Content-Disposition 带原文件名。"""

    url: str
    expires_at: datetime
    filename: str


class ChunkOut(BaseSchema):
    """在线版本的一个分块；source_type 0 是正文，1 是关联问题。"""

    id: str
    paragraph_id: str
    position: int
    source_type: int
    content: str
    enabled: bool


class TagCountOut(BaseSchema):
    tag: str
    count: int
