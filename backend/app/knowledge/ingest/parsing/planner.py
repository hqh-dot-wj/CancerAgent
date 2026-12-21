"""解析计划：本地解析之后，决定哪些页送 OCR（docs/design/knowledge-v1.md 第 4.4 节）。

ocr_available 只表示知识库或配置里有 OCR 路由；能不能外发由网关按驻留级别把关，不在这里判断。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.knowledge.enums import ParseMode
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.ir import ParsedDocument

__all__ = ["ParseDecision", "decide", "skipped_pages_warning"]

SKIPPED_PAGES_WARNING = "ocr_skipped_pages"


@dataclass(frozen=True, slots=True)
class ParseDecision:
    ocr_pages: tuple[int, ...]  # 要送 OCR 的页；() 表示不调 OCR
    whole_file: bool  # True：整份文件送 OCR（ocr 模式的 PDF，或图片）
    error_code: DocumentErrorCode | None  # 不为 None 时，文档直接以该码失败
    warnings: tuple[str, ...]

    @property
    def needs_ocr(self) -> bool:
        return self.whole_file or bool(self.ocr_pages)


def skipped_pages_warning(pages: tuple[int, ...]) -> str:
    return f"{SKIPPED_PAGES_WARNING}:{','.join(str(page) for page in pages)}"


def _local_only(parsed: ParsedDocument) -> ParseDecision:
    """从不调 OCR：全部页都要 OCR 时没有可用文字，直接失败；部分页要 OCR 时跳过并告警。"""
    warnings = parsed.warnings
    if parsed.ocr_pages:
        all_pages = parsed.page_count is not None and len(parsed.ocr_pages) >= parsed.page_count
        if all_pages or not parsed.blocks:
            return ParseDecision((), False, DocumentErrorCode.OCR_REQUIRED, warnings)
        warnings = (*warnings, skipped_pages_warning(parsed.ocr_pages))
    return ParseDecision((), False, None, warnings)


def _whole_file(ocr_available: bool, warnings: tuple[str, ...]) -> ParseDecision:
    if not ocr_available:
        return ParseDecision((), False, DocumentErrorCode.OCR_UNAVAILABLE, warnings)
    return ParseDecision((), True, None, warnings)


def decide(
    *,
    mode: ParseMode,
    parsed: ParsedDocument,
    ocr_available: bool,
    is_image: bool,
    is_pdf: bool = False,
) -> ParseDecision:
    """图片不论模式都整份送 OCR；ocr 模式下 PDF 整份送 OCR，其他格式照常本地解析。"""
    if is_image or (mode is ParseMode.OCR and is_pdf):
        return _whole_file(ocr_available, parsed.warnings)
    if mode is ParseMode.LOCAL or not parsed.ocr_pages or not ocr_available:
        return _local_only(parsed)
    return ParseDecision(parsed.ocr_pages, False, None, parsed.warnings)
