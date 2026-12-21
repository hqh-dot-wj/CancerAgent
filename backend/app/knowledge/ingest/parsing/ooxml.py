"""OOXML（docx、xlsx、pptx）解析前的安全检查（docs/design/knowledge-v1.md 第 4.3 节）。

上传的文件不可信：先只读 zip 目录拦下压缩炸弹，不解压。加了打开密码的 Office 文件不是 zip，
而是装着 EncryptedPackage 流的 CFB 复合文件，单独识别成 ENCRYPTED_FILE。
这里自己解析的 XML 一律走 defusedxml，并禁止 DTD，防 XXE 和实体膨胀。
"""

from __future__ import annotations

import io
import zipfile

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError as XmlSyntaxError
from defusedxml.ElementTree import fromstring as parse_xml

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits

__all__ = ["CFB_MAGIC", "ZIP_MAGIC", "check_archive", "check_main_part", "looks_like_package"]

ZIP_MAGIC = b"PK\x03\x04"
CFB_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # OLE 复合文件：旧版 Office，或加了密码的 OOXML
# 加密的 OOXML 在 CFB 目录里一定有这个流；目录项名按 UTF-16LE 存放
_ENCRYPTED_PACKAGE = "EncryptedPackage".encode("utf-16-le")
_ZIP_FLAG_ENCRYPTED = 0x1
# 解压后不到 1 MiB 的条目不查压缩比：未压缩位图、重复的表格 XML 常超 200 倍，
# 却炸不了内存；解压总量另有 max_unzipped_bytes 兜底
RATIO_CHECK_MIN_BYTES = 1024 * 1024
_CONTENT_TYPES = "[Content_Types].xml"


def looks_like_package(head: bytes) -> bool:
    """zip 是正常的 OOXML；CFB 可能是加了密码的 OOXML，交给 check_archive 细分。"""
    return head.startswith((ZIP_MAGIC, CFB_MAGIC))


def check_archive(data: bytes, limits: ParseLimits) -> None:
    """只读 zip 目录、不解压：条目数、解压后的总大小、单个条目的压缩比都不能超限。

    读条目用的是标准库 zipfile，它按目录里声明的大小截断输出并校验 CRC，所以声明值可信。
    """
    if data.startswith(CFB_MAGIC):
        raise _compound_file_error(data)
    entries = _zip_entries(data)
    if len(entries) > limits.max_zip_entries:
        raise _bomb(f"压缩包里有 {len(entries)} 个条目，最多 {limits.max_zip_entries} 个")
    total = sum(entry.file_size for entry in entries)
    if total > limits.max_unzipped_bytes:
        raise _bomb(f"解压后共 {total} 字节，最多 {limits.max_unzipped_bytes} 字节")
    for entry in entries:
        _check_entry(entry, limits)


def check_main_part(data: bytes, content_types: frozenset[str]) -> None:
    """[Content_Types].xml 要声明本格式的主部件；xlsx 改名成 .docx 这类算扩展名和内容不符。"""
    if not _declared_content_types(data) & content_types:
        raise ParseError(DocumentErrorCode.UNSUPPORTED_FILE_TYPE, "文件内容和扩展名不符")


def _compound_file_error(data: bytes) -> ParseError:
    if _ENCRYPTED_PACKAGE in data:
        return ParseError(DocumentErrorCode.ENCRYPTED_FILE, "文件设置了打开密码")
    return ParseError(
        DocumentErrorCode.UNSUPPORTED_FILE_TYPE, "不支持旧版 Office 二进制格式（doc、xls、ppt）"
    )


def _zip_entries(data: bytes) -> list[zipfile.ZipInfo]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return archive.infolist()
    except zipfile.BadZipFile as exc:
        raise ParseError(DocumentErrorCode.PARSE_FAILED, "文件已损坏，无法读取") from exc


def _check_entry(entry: zipfile.ZipInfo, limits: ParseLimits) -> None:
    if entry.flag_bits & _ZIP_FLAG_ENCRYPTED:
        raise ParseError(DocumentErrorCode.ENCRYPTED_FILE, "文件里有加密的条目")
    too_dense = entry.file_size > max(entry.compress_size, 1) * limits.max_compression_ratio
    if too_dense and entry.file_size >= RATIO_CHECK_MIN_BYTES:
        raise _bomb(f"有条目的压缩比超过 {limits.max_compression_ratio} 倍")


def _bomb(detail: str) -> ParseError:
    return ParseError(DocumentErrorCode.ARCHIVE_BOMB, detail)


def _declared_content_types(data: bytes) -> frozenset[str]:
    """Default 和 Override 声明的全部类型；没有 [Content_Types].xml 就不是 OOXML，返回空集。"""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if _CONTENT_TYPES not in archive.namelist():
            return frozenset()
        raw = archive.read(_CONTENT_TYPES)
    try:
        root = parse_xml(raw, forbid_dtd=True)
    except (XmlSyntaxError, DefusedXmlException) as exc:
        raise ParseError(DocumentErrorCode.PARSE_FAILED, "文件结构已损坏") from exc
    return frozenset(str(item.get("ContentType", "")) for item in root)
