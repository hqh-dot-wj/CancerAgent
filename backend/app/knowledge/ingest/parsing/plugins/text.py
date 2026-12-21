"""纯文本插件：先按 UTF-8 解码，失败再用 charset-normalizer 判断编码；按空行分段。"""

from __future__ import annotations

import codecs
import re

from charset_normalizer import from_bytes

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.ir import Block, BlockKind, ParsedDocument
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits, TextBudget

__all__ = ["TextPlugin"]

_DETECT_SAMPLE_BYTES = 1024 * 1024  # 判断编码只看开头 1 MiB，大文件不必整份扫描
# UTF-32 LE 的 BOM 以 UTF-16 LE 的 BOM 开头，所以先查 UTF-32
_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
# 没有 BOM 的 UTF-16/32 开头必有 NUL 字节，matches 已经拒绝；短的 GBK 文本常被误判成它们
_NO_BOM_EXCLUDED = ["utf_16", "utf_16_be", "utf_16_le", "utf_32", "utf_32_be", "utf_32_le"]
_PREFERRED = ("gb18030", "big5")
_CHAOS_TIE = 0.001
_BLANK_LINES = re.compile(r"\n[ \t\f\v]*\n+")


def _bom_encoding(data: bytes) -> str | None:
    return next((encoding for bom, encoding in _BOMS if data.startswith(bom)), None)


def decode_text(data: bytes) -> str:
    """按 BOM、严格 UTF-8、编码探测的顺序解码；markdown、html 插件也用它。"""
    encoding = _bom_encoding(data)
    if encoding is not None:
        return data.decode(encoding, errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    detected = _detect(data[:_DETECT_SAMPLE_BYTES])
    if detected is None:
        raise ParseError(DocumentErrorCode.PARSE_FAILED, "无法识别文本编码")
    return data.decode(detected, errors="replace")


def _detect(sample: bytes) -> str | None:
    """短的中文文本常和韩文、日文编码打平（chaos 相同）：打平时按 _PREFERRED 的顺序选。"""
    matches = [match for match in from_bytes(sample, cp_exclusion=_NO_BOM_EXCLUDED)]
    if not matches:
        return None
    best_chaos = min(match.chaos for match in matches)
    tied = [match.encoding for match in matches if match.chaos <= best_chaos + _CHAOS_TIE]
    return next((encoding for encoding in _PREFERRED if encoding in tied), tied[0])


class TextPlugin:
    name = "text"
    extensions = frozenset({".txt"})

    def matches(self, head: bytes) -> bool:
        """纯文本没有魔数：带 BOM，或者不含 NUL 字节，就当它是文本。"""
        return _bom_encoding(head) is not None or b"\x00" not in head

    def parse(self, data: bytes, *, filename: str, limits: ParseLimits) -> ParsedDocument:
        _ = filename
        budget = TextBudget(limits)
        text = budget.take(decode_text(data)).replace("\r\n", "\n").replace("\r", "\n")
        paragraphs = (part.strip() for part in _BLANK_LINES.split(text))
        blocks = tuple(Block(BlockKind.PARAGRAPH, part) for part in paragraphs if part)
        return ParsedDocument(blocks=blocks, page_count=None)
