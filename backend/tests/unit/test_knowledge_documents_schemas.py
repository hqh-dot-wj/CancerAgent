"""文档接口的模型：上传声明的校验（sha256、文件名里的不可见字符、MIME），表行到输出的转换。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.knowledge.enums import DocumentStage, DocumentStatus
from app.knowledge.schemas.documents import DocumentOut, ParagraphOut, UploadCreateIn
from app.knowledge.tables import DocumentTable, ParagraphTable

pytestmark = pytest.mark.unit

SHA = "AB" * 32
NOW = datetime(2026, 12, 21, tzinfo=UTC)


def test_upload_in_lowercases_sha_and_normalizes_name() -> None:
    data = UploadCreateIn.model_validate(
        {"filename": " 安装手册.pdf ", "size_bytes": 10, "sha256": SHA}
    )
    assert data.sha256 == SHA.lower()
    assert data.filename == "安装手册.pdf"
    assert data.mime_type is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"filename": "invoice\u202efdp.exe"},  # 双向控制符：显示成 invoiceexe.pdf
        {"filename": ""},
        {"filename": "a" * 256},
        {"size_bytes": 0},
        {"sha256": "z" * 64},
        {"sha256": "ab" * 31},
        {"mime_type": "text/plain; charset=utf-8"},
        {"mime_type": "pdf"},
    ],
)
def test_upload_in_rejects_bad_declarations(overrides: dict[str, object]) -> None:
    payload: dict[str, object] = {"filename": "a.txt", "size_bytes": 1, "sha256": SHA}
    with pytest.raises(ValidationError):
        UploadCreateIn.model_validate(payload | overrides)


def test_upload_in_accepts_office_mime_type() -> None:
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    data = UploadCreateIn(filename="a.docx", size_bytes=1, sha256=SHA, mime_type=mime)
    assert data.mime_type == mime


def test_document_out_from_row() -> None:
    document_id, kb_id = uuid.uuid4(), uuid.uuid4()
    row = DocumentTable(
        id=document_id,
        kb_id=kb_id,
        name="手册.txt",
        mime_type="text/plain",
        size_bytes=12,
        sha256=SHA.lower(),
        storage_key=f"raw/{kb_id}/{document_id}/手册.txt",
        status="failed",
        stage="embed",
        enabled=True,
        active_version=2,
        build_version=3,
        page_count=None,
        parse_report={"plugin": "text"},
        error_code="EMBED_FAILED",
        error_detail="向量化失败",
        uploaded_by="u_1",
        created_at=NOW,
        updated_at=NOW,
    )
    out = DocumentOut.from_row(row)
    assert (out.id, out.kb_id) == (str(document_id), str(kb_id))
    assert out.status is DocumentStatus.FAILED and out.stage is DocumentStage.EMBED
    assert "storage_key" not in out.model_dump()  # 内部对象键不对外
    assert out.warnings == []
    row.stage = None
    assert DocumentOut.from_row(row).stage is None


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        (
            {"warnings": ["figures_failed:1", "ocr_skipped_pages:3,7"]},
            ["figures_failed:1", "ocr_skipped_pages:3,7"],
        ),
        # 只收非空字符串，其余项丢掉，顺序不变
        (
            {"warnings": [3, "figures_unreadable:2", None, "", {"code": "x"}]},
            ["figures_unreadable:2"],
        ),
        ({"warnings": "figures_failed:1"}, []),
        ({"warnings": None}, []),
        ({"plugin": "text"}, []),
        ({}, []),
    ],
)
def test_document_out_carries_report_warnings(
    report: dict[str, object], expected: list[str]
) -> None:
    row = DocumentTable(
        id=uuid.uuid4(),
        kb_id=uuid.uuid4(),
        name="手册.pdf",
        mime_type="application/pdf",
        size_bytes=12,
        sha256=SHA.lower(),
        status="ready",
        enabled=True,
        active_version=1,
        parse_report=report,
        uploaded_by="u_1",
        created_at=NOW,
        updated_at=NOW,
    )
    assert DocumentOut.from_row(row).warnings == expected


def test_paragraph_out_from_row() -> None:
    paragraph_id = uuid.uuid4()
    row = ParagraphTable(
        id=paragraph_id,
        kb_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        doc_version=1,
        position=3,
        title_path=["安装", "准备"],
        content="先装依赖",
        page_start=2,
        page_end=3,
        token_count=4,
    )
    out = ParagraphOut.from_row(row)
    assert out.id == str(paragraph_id)
    assert (out.position, out.title_path, out.page_start, out.page_end) == (
        3,
        ["安装", "准备"],
        2,
        3,
    )
