"""K1 解析：OOXML 安全检查（压缩炸弹、加密、主部件类型），以及三个 OOXML 插件共同的入口检查。"""

from __future__ import annotations

import pytest

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import ParseError, ParseLimits
from app.knowledge.ingest.parsing.ooxml import check_archive, check_main_part, looks_like_package
from app.knowledge.ingest.parsing.plugins.docx import DocxPlugin
from app.knowledge.ingest.parsing.plugins.pptx import PptxPlugin
from app.knowledge.ingest.parsing.plugins.xlsx import XlsxPlugin
from app.knowledge.ingest.parsing.registry import ParserPlugin
from tests.helpers.knowledge_parsing_samples import (
    DOCX_MAIN,
    ROOT_RELS,
    cfb_bytes,
    content_types,
    mark_entries_encrypted,
    zip_bytes,
)

pytestmark = pytest.mark.unit

OOXML_PLUGINS: list[ParserPlugin] = [DocxPlugin(), XlsxPlugin(), PptxPlugin()]
ZEROS = bytes(1024 * 1024)  # deflate 之后约 1 KiB，压缩比上千


def _error(data: bytes, limits: ParseLimits | None = None) -> DocumentErrorCode:
    with pytest.raises(ParseError) as error:
        check_archive(data, limits or ParseLimits())
    return error.value.code


def test_normal_package_passes() -> None:
    check_archive(zip_bytes({"a.xml": b"<a/>", "b.xml": b"<b/>"}), ParseLimits())


def test_too_many_entries_is_bomb() -> None:
    data = zip_bytes({f"{index}.xml": b"<a/>" for index in range(3)})
    assert _error(data, ParseLimits(max_zip_entries=2)) is DocumentErrorCode.ARCHIVE_BOMB
    check_archive(data, ParseLimits(max_zip_entries=3))


def test_total_unzipped_size_is_bomb() -> None:
    data = zip_bytes({"a.bin": bytes(600), "b.bin": bytes(600)}, compression=0)
    assert _error(data, ParseLimits(max_unzipped_bytes=1000)) is DocumentErrorCode.ARCHIVE_BOMB


def test_compression_ratio_is_bomb() -> None:
    data = zip_bytes({"zeros.bin": ZEROS})
    assert _error(data) is DocumentErrorCode.ARCHIVE_BOMB
    check_archive(data, ParseLimits(max_compression_ratio=2000))


def test_small_dense_entries_skip_ratio_check() -> None:
    """未压缩位图、重复的表格 XML 常超 200 倍；不到 1 MiB 的条目炸不了内存，不按炸弹处理。"""
    check_archive(zip_bytes({"sheet.xml": bytes(512 * 1024)}), ParseLimits())


def test_encrypted_office_file_is_cfb() -> None:
    encrypted = cfb_bytes("EncryptionInfo", "EncryptedPackage")
    assert _error(encrypted) is DocumentErrorCode.ENCRYPTED_FILE
    assert _error(cfb_bytes("WordDocument")) is DocumentErrorCode.UNSUPPORTED_FILE_TYPE


def test_encrypted_zip_entry() -> None:
    data = mark_entries_encrypted(zip_bytes({"a.xml": b"<a/>"}))
    assert _error(data) is DocumentErrorCode.ENCRYPTED_FILE


def test_broken_zip_is_parse_failed() -> None:
    assert _error(b"PK\x03\x04" + b"garbage" * 10) is DocumentErrorCode.PARSE_FAILED


def test_looks_like_package() -> None:
    assert looks_like_package(zip_bytes({"a": b""}))
    assert looks_like_package(cfb_bytes("EncryptedPackage"))
    assert not looks_like_package(b"%PDF-1.7")


def test_main_part_must_match_format() -> None:
    expected = frozenset({DOCX_MAIN})
    good = zip_bytes({"[Content_Types].xml": content_types(("/word/document.xml", DOCX_MAIN))})
    check_main_part(good, expected)
    other = zip_bytes({"[Content_Types].xml": content_types(("/xl/workbook.xml", "x/y+xml"))})
    missing = zip_bytes({"word/document.xml": b"<w/>"})
    for data in (other, missing):
        with pytest.raises(ParseError) as error:
            check_main_part(data, expected)
        assert error.value.code is DocumentErrorCode.UNSUPPORTED_FILE_TYPE


def test_content_types_with_dtd_is_rejected() -> None:
    evil = b'<?xml version="1.0"?><!DOCTYPE Types [<!ENTITY x "y">]><Types>&x;</Types>'
    with pytest.raises(ParseError) as error:
        check_main_part(zip_bytes({"[Content_Types].xml": evil}), frozenset({DOCX_MAIN}))
    assert error.value.code is DocumentErrorCode.PARSE_FAILED


@pytest.mark.parametrize("plugin", OOXML_PLUGINS, ids=lambda plugin: plugin.name)
def test_ooxml_plugins_report_encrypted_and_legacy_files(plugin: ParserPlugin) -> None:
    for data, code in (
        (cfb_bytes("EncryptionInfo", "EncryptedPackage"), DocumentErrorCode.ENCRYPTED_FILE),
        (cfb_bytes("WordDocument"), DocumentErrorCode.UNSUPPORTED_FILE_TYPE),
        (zip_bytes({"zeros.bin": ZEROS}), DocumentErrorCode.ARCHIVE_BOMB),
        (zip_bytes({"a.txt": b"not ooxml"}), DocumentErrorCode.UNSUPPORTED_FILE_TYPE),
    ):
        assert plugin.matches(data[:8192])
        with pytest.raises(ParseError) as error:
            plugin.parse(data, filename="x", limits=ParseLimits())
        assert error.value.code is code


def test_library_error_becomes_parse_failed() -> None:
    broken = zip_bytes(
        {
            "[Content_Types].xml": content_types(("/word/document.xml", DOCX_MAIN)),
            "_rels/.rels": ROOT_RELS,
            "word/document.xml": b"<w:document><unclosed",
        }
    )
    with pytest.raises(ParseError) as error:
        DocxPlugin().parse(broken, filename="a.docx", limits=ParseLimits())
    assert error.value.code is DocumentErrorCode.PARSE_FAILED
    assert error.value.__cause__ is not None
    assert "unclosed" not in error.value.detail
