"""文档接口的请求、响应模型（docs/design/knowledge-v1.md 第 11.2 节）。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any

from pydantic import Field, field_validator

from app.core.schemas import BaseSchema
from app.iam.schemas.names import NAME_RULE
from app.knowledge.enums import DocumentStage, DocumentStatus
from app.knowledge.tables import DocumentTable, ParagraphTable

__all__ = [
    "DocumentDetailOut",
    "DocumentOut",
    "ParagraphOut",
    "UploadCreateIn",
    "UploadCreatedOut",
    "UploadTicketOut",
]

FILENAME_MAX_LENGTH = 255
MIME_TYPE_MAX_LENGTH = 128
SHA256_PATTERN = r"^[0-9a-fA-F]{64}$"
# type/subtype，不带参数：预签名表单要求浏览器原样带回这个 Content-Type
MIME_TYPE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
# 文件名按名称规则拒绝不可见字符：双向控制符能把 a\u202egpj.exe 显示成 aexe.jpg
FileName = Annotated[str, Field(min_length=1, max_length=FILENAME_MAX_LENGTH), NAME_RULE]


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


class DocumentOut(BaseSchema):
    """stage：processing 时是下一个或正在执行的阶段，failed 时是失败的阶段。

    warnings：parse_report.warnings 的告警码（如 figures_not_described:3），列表上据此显示告警图标。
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
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    @classmethod
    def from_row(cls, row: DocumentTable) -> DocumentOut:
        return cls(**cls.fields_of(row))


class DocumentDetailOut(DocumentOut):
    """paragraph_count、chunk_count 只数正在提供检索的版本（active_version）。"""

    parse_report: dict[str, Any]
    paragraph_count: int
    chunk_count: int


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

    @classmethod
    def from_row(cls, row: ParagraphTable) -> ParagraphOut:
        return cls(
            id=str(row.id),
            position=row.position,
            title_path=list(row.title_path or ()),
            content=row.content,
            page_start=row.page_start,
            page_end=row.page_end,
            token_count=row.token_count,
        )
