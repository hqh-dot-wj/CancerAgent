"""解析限制与解析错误（docs/design/knowledge-v1.md 第 4.3 节）。

上传的文件不可信：页数、字数、解压后大小都要设上限，超出就以对应的错误码失败。
文档里的图片也有上限（knowledge-figures-v1.md 第 3.2、9 节），超出的只记原因，不让解析失败。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import Settings
from app.knowledge.errors import DocumentErrorCode

__all__ = ["PARSE_ERROR_CODES", "ParseError", "ParseLimits", "TextBudget"]

DEFAULT_MAX_PAGES = 2000
DEFAULT_MAX_CHARS = 10_000_000
DEFAULT_MAX_UNZIPPED_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_ZIP_ENTRIES = 10_000
DEFAULT_MAX_COMPRESSION_RATIO = 200
DEFAULT_FIGURE_MAX_BYTES = 10 * 1024 * 1024  # 单张图超过它不解码，记 too_large
DEFAULT_FIGURE_MAX_PIXELS = 40_000_000  # 宽×高超过它不解码，记 too_large
DEFAULT_FIGURE_MAX_INSPECTED = 500  # 一份文档最多检查这么多张不同的图，再多的记 over_limit

# 插件只能抛这几个码；其余库内异常由解析阶段统一记成 PARSE_FAILED，原文只进日志
PARSE_ERROR_CODES: frozenset[DocumentErrorCode] = frozenset(
    {
        DocumentErrorCode.TOO_MANY_PAGES,
        DocumentErrorCode.TEXT_TOO_LONG,
        DocumentErrorCode.ARCHIVE_BOMB,
        DocumentErrorCode.ENCRYPTED_FILE,
        DocumentErrorCode.UNSUPPORTED_FILE_TYPE,
        DocumentErrorCode.PARSE_FAILED,
    }
)


class ParseError(Exception):
    """detail 会写进文档行的 error_detail 给人看：不放库内异常原文、路径和密钥。"""

    def __init__(self, code: DocumentErrorCode, detail: str = "") -> None:
        if code not in PARSE_ERROR_CODES:
            raise ValueError(f"解析错误码不在白名单里: {code}")
        super().__init__(f"{code.value}: {detail}" if detail else code.value)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class ParseLimits:
    max_pages: int = DEFAULT_MAX_PAGES
    max_chars: int = DEFAULT_MAX_CHARS
    max_unzipped_bytes: int = DEFAULT_MAX_UNZIPPED_BYTES
    max_zip_entries: int = DEFAULT_MAX_ZIP_ENTRIES
    max_compression_ratio: int = DEFAULT_MAX_COMPRESSION_RATIO
    figure_max_bytes: int = DEFAULT_FIGURE_MAX_BYTES
    figure_max_pixels: int = DEFAULT_FIGURE_MAX_PIXELS
    figure_max_inspected: int = DEFAULT_FIGURE_MAX_INSPECTED
    # 插件最多留这么多张「有内容的不同图片」的原始字节（ParsedDocument.figure_images）；
    # 0 表示一张都不留，只计数分类
    figure_keep: int = 0

    @classmethod
    def from_settings(cls, settings: Settings, *, figure_keep: int = 0) -> ParseLimits:
        return cls(
            max_pages=settings.knowledge_parse_max_pages,
            max_chars=settings.knowledge_parse_max_chars,
            max_unzipped_bytes=settings.knowledge_parse_max_unzipped_bytes,
            figure_max_bytes=settings.knowledge_figure_max_bytes,
            figure_max_pixels=settings.knowledge_figure_max_pixels,
            figure_max_inspected=settings.knowledge_figure_max_extract,
            figure_keep=figure_keep,
        )

    def check_pages(self, pages: int) -> None:
        if pages > self.max_pages:
            raise ParseError(
                DocumentErrorCode.TOO_MANY_PAGES, f"共 {pages} 页，最多 {self.max_pages} 页"
            )


class TextBudget:
    """边解析边累计字数，超过 max_chars 立刻停下，不等整份解析完再判断。"""

    def __init__(self, limits: ParseLimits) -> None:
        self._max = limits.max_chars
        self._used = 0

    @property
    def used(self) -> int:
        return self._used

    def take(self, text: str) -> str:
        self._used += len(text)
        if self._used > self._max:
            raise ParseError(DocumentErrorCode.TEXT_TOO_LONG, f"文字超过 {self._max} 个字符")
        return text
