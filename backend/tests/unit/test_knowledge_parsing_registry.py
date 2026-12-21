"""K1 解析：内置插件的注册，以及 resolve_plugin 按扩展名选插件、用魔数核对。"""

from __future__ import annotations

import docx
import openpyxl
import pytest
from pptx import Presentation

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import ParseError, resolve_plugin, supported_extensions
from app.knowledge.ingest.parsing.registry import IMAGE_EXTENSIONS
from tests.helpers.knowledge_parsing_samples import (
    BMP,
    JPEG,
    PNG,
    TIFF_LE,
    WEBP,
    cfb_bytes,
    pdf_bytes,
    saved,
)

pytestmark = pytest.mark.unit

DOCX = saved(docx.Document())
XLSX = saved(openpyxl.Workbook())
PPTX = saved(Presentation())
PDF = pdf_bytes(["Some text layer on the only page."])
HTML = "<html><body><p>正文</p></body></html>".encode()
MARKDOWN = "# 标题\n\n正文".encode()


def test_all_builtin_extensions_are_registered() -> None:
    documents = {
        ".txt",
        ".csv",
        ".tsv",
        ".md",
        ".markdown",
        ".html",
        ".htm",
        ".docx",
        ".xlsx",
        ".pptx",
        ".pdf",
    }
    assert supported_extensions() == documents | IMAGE_EXTENSIONS


@pytest.mark.parametrize(
    ("filename", "data", "plugin"),
    [
        ("说明.txt", "纯文本".encode(), "text"),
        ("README.md", MARKDOWN, "markdown"),
        ("notes.MARKDOWN", MARKDOWN, "markdown"),
        ("page.html", HTML, "html"),
        ("page.htm", HTML, "html"),
        ("合同.docx", DOCX, "docx"),
        ("encrypted.docx", cfb_bytes("EncryptedPackage"), "docx"),
        ("报表.xlsx", XLSX, "xlsx"),
        ("汇报.pptx", PPTX, "pptx"),
        ("扫描件.PDF", PDF, "pdf"),
        ("a.png", PNG, "image"),
        ("a.jpg", JPEG, "image"),
        ("a.jpeg", JPEG, "image"),
        ("a.bmp", BMP, "image"),
        ("a.tif", TIFF_LE, "image"),
        ("a.tiff", TIFF_LE, "image"),
        ("a.webp", WEBP, "image"),
    ],
)
def test_resolve_plugin_by_extension(filename: str, data: bytes, plugin: str) -> None:
    assert resolve_plugin(filename, data).name == plugin


@pytest.mark.parametrize(
    ("filename", "data"),
    [
        ("a.pdf", b"hello, not a pdf"),
        ("a.docx", PDF),
        ("a.xlsx", b"plain text"),
        ("a.pptx", PNG),
        ("a.png", PDF),
        ("a.html", b"\x00\x01binary<"),
        ("a.md", DOCX),
        ("a.doc", cfb_bytes("WordDocument")),
        ("a.zip", DOCX),
        ("noext", b"text"),
    ],
)
def test_resolve_plugin_rejects_mismatch(filename: str, data: bytes) -> None:
    with pytest.raises(ParseError) as error:
        resolve_plugin(filename, data)
    assert error.value.code is DocumentErrorCode.UNSUPPORTED_FILE_TYPE
