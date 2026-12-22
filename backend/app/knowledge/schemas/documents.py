"""文档接口的请求、响应模型（docs/design/knowledge-v1.md 第 11.2 节）。"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, Self

from pydantic import Field, ValidationError, field_validator, model_validator

from app.core.schemas import BaseSchema
from app.iam.schemas.names import NAME_RULE
from app.knowledge.enums import (
    DocumentSourceType,
    DocumentStage,
    DocumentStatus,
    ParagraphOrigin,
)
from app.knowledge.errors import tag_invalid
from app.knowledge.tables import DocumentTable, ParagraphTable

__all__ = [
    "DOCUMENT_TAGS_MAX",
    "DOCUMENT_TAG_MAX_LENGTH",
    "DocumentDetailOut",
    "DocumentOut",
    "DocumentUpdateIn",
    "ParagraphOut",
    "StageTimingOut",
    "UploadCreateIn",
    "UploadCreatedOut",
    "UploadTicketOut",
    "normalize_document_tags",
]

FILENAME_MAX_LENGTH = 255
MIME_TYPE_MAX_LENGTH = 128
DOCUMENT_TAG_MAX_LENGTH = 32
DOCUMENT_TAGS_MAX = 20
SHA256_PATTERN = r"^[0-9a-fA-F]{64}$"
# type/subtype，不带参数：预签名表单要求浏览器原样带回这个 Content-Type
MIME_TYPE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
# 文件名按名称规则拒绝不可见字符：双向控制符能把 a\u202egpj.exe 显示成 aexe.jpg
FileName = Annotated[str, Field(min_length=1, max_length=FILENAME_MAX_LENGTH), NAME_RULE]


def normalize_document_tags(raw_tags: Sequence[str]) -> list[str]:
    """规范化文档业务标签：NFC、去首尾空白、去重（保留首次顺序），超长或含控制符报 400。"""
    cleaned: dict[str, None] = {}
    for raw in raw_tags:
        tag = unicodedata.normalize("NFC", raw).strip()
        if not tag:
            continue
        if len(tag) > DOCUMENT_TAG_MAX_LENGTH:
            raise tag_invalid(f"单个标签不能超过 {DOCUMENT_TAG_MAX_LENGTH} 个字符")
        if any(unicodedata.category(ch).startswith("C") for ch in tag):
            raise tag_invalid("标签不能包含控制字符或不可见字符")
        cleaned[tag] = None
    if len(cleaned) > DOCUMENT_TAGS_MAX:
        raise tag_invalid(f"单个文档最多设置 {DOCUMENT_TAGS_MAX} 个标签")
    return list(cleaned)


def ensure_utc_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class DocumentUpdateIn(BaseSchema):
    """在线更新文档的业务标签与过期时间；expires_at 显式传 null 表示清空过期时间。"""

    tags: list[str] | None = None
    expires_at: datetime | None = None

    @field_validator("expires_at")
    @classmethod
    def _utc_expires(cls, value: datetime | None) -> datetime | None:
        return ensure_utc_datetime(value)

    @model_validator(mode="after")
    def _validate_fields(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("至少需要修改一个字段")
        if "tags" in self.model_fields_set and self.tags is None:
            raise ValueError("tags 不能为 null，清空请传空数组 []")
        return self


class UploadCreateIn(BaseSchema):
    """sha256 由客户端声明，解析时核对；不一致时文档以 CHECKSUM_MISMATCH 失败。"""

    filename: FileName
    size_bytes: int = Field(ge=1)
    sha256: str = Field(pattern=SHA256_PATTERN)
    mime_type: str | None = Field(
        default=None, max_length=MIME_TYPE_MAX_LENGTH, pattern=MIME_TYPE_PATTERN
    )

    @field_validator("sha256")
    @classmethod
    def _lower_sha256(cls, value: str) -> str:
        """去重按库里的小写值比较。"""
        return value.lower()


def _report_warnings(report: Mapping[str, Any] | None) -> list[str]:
    """parse_report.warnings 里的告警码：只收非空字符串，缺省或不是列表时为空。"""
    raw = (report or {}).get("warnings")
    if not isinstance(raw, list):
        return []
    return [code for code in raw if isinstance(code, str) and code]


class StageTimingOut(BaseSchema):
    """本次构建里一个阶段的时间（knowledge-admin-v2.md 第 2.2 节）；runs 是被认领的次数。"""

    started_at: datetime | None = None
    finished_at: datetime | None = None
    ms: float | None = None
    runs: int = 0


def _stage_timings(raw: Mapping[str, Any] | None) -> dict[str, StageTimingOut]:
    """读不懂的阶段名、写坏的条目跳过：时间只是读数，不让文档读失败。"""
    if not isinstance(raw, Mapping):
        return {}
    timings: dict[str, StageTimingOut] = {}
    for stage, entry in raw.items():
        if not isinstance(entry, Mapping):
            continue
        try:
            timings[str(stage)] = StageTimingOut.model_validate(entry)
        except ValidationError:
            continue
    return timings


class DocumentOut(BaseSchema):
    """stage：processing 时是下一个或正在执行的阶段，failed 时是失败的阶段。

    warnings：parse_report.warnings 的告警码（如 figures_not_described:3），列表上据此显示告警图标。
    stage_timings、build_started_at、ready_at 只描述本次构建；attempts 是当前阶段已重试的次数。
    """

    id: str
    kb_id: str
    name: str
    mime_type: str
    size_bytes: int
    sha256: str
    status: DocumentStatus
    stage: DocumentStage | None
    enabled: bool
    active_version: int
    build_version: int | None
    page_count: int | None
    error_code: str | None
    error_detail: str | None
    warnings: list[str]
    uploaded_by: str
    source_type: DocumentSourceType = DocumentSourceType.FILE
    source_url: str | None = None
    tags: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None
    attempts: int = 0
    stage_timings: dict[str, StageTimingOut] = Field(default_factory=dict)
    build_started_at: datetime | None = None
    ready_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def fields_of(cls, row: DocumentTable) -> dict[str, Any]:
        """详情模型在这些字段上再加统计，共用同一份取值。"""
        return {
            "id": str(row.id),
            "kb_id": str(row.kb_id),
            "name": row.name,
            "mime_type": row.mime_type,
            "size_bytes": row.size_bytes,
            "sha256": row.sha256,
            "status": DocumentStatus(row.status),
            "stage": DocumentStage(row.stage) if row.stage is not None else None,
            "enabled": row.enabled,
            "active_version": row.active_version,
            "build_version": row.build_version,
            "page_count": row.page_count,
            "error_code": row.error_code,
            "error_detail": row.error_detail,
            "warnings": _report_warnings(row.parse_report),
            "uploaded_by": row.uploaded_by,
            "source_type": DocumentSourceType(row.source_type or DocumentSourceType.FILE),
            "source_url": row.source_url,
            "tags": list(row.tags or ()),
            "expires_at": row.expires_at,
            "attempts": row.attempts or 0,
            "stage_timings": _stage_timings(row.stage_timings),
            "build_started_at": row.build_started_at,
            "ready_at": row.ready_at,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    @classmethod
    def from_row(cls, row: DocumentTable) -> DocumentOut:
        return cls(**cls.fields_of(row))


class DocumentDetailOut(DocumentOut):
    """各项计数只数正在提供检索的版本（active_version）。

    chunk_count 只数正文分块，关联问题在 question_count；edited、added、removed 三项是手工修改的
    段落数，重新分块、重新解析的确认框据此提示（knowledge-admin-v2.md 第 4 节）。
    """

    parse_report: dict[str, Any]
    paragraph_count: int
    chunk_count: int
    question_count: int = 0
    edited_paragraph_count: int = 0
    added_paragraph_count: int = 0
    removed_paragraph_count: int = 0


class UploadTicketOut(BaseSchema):
    """浏览器把 fields 原样放进 multipart 表单、最后附上 file 字段，POST 到 url。"""

    url: str
    fields: dict[str, str]
    expires_at: datetime


class UploadCreatedOut(BaseSchema):
    document: DocumentOut
    upload: UploadTicketOut


class ParagraphOut(BaseSchema):
    id: str
    position: int
    title_path: list[str]
    content: str
    page_start: int | None
    page_end: int | None
    token_count: int
    enabled: bool = True
    question_count: int = 0
    origin: ParagraphOrigin = ParagraphOrigin.PARSED

    @classmethod
    def from_row(cls, row: ParagraphTable, *, question_count: int = 0) -> ParagraphOut:
        return cls(
            id=str(row.id),
            position=row.position,
            title_path=list(row.title_path or ()),
            content=row.content,
            page_start=row.page_start,
            page_end=row.page_end,
            token_count=row.token_count,
            enabled=True if row.enabled is None else row.enabled,
            question_count=question_count,
            origin=ParagraphOrigin(row.origin or ParagraphOrigin.PARSED),
        )
