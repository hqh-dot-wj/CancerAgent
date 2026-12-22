"""解析计划：本地解析之后，决定哪些页送 OCR（docs/design/knowledge-v1.md 第 4.4 节）。

ocr_available 只表示知识库或配置里有 OCR 路由；能不能外发由网关按驻留级别把关，不在这里判断。

有页要 OCR 却不调时写明原因，仅本地模式是 PARSE_MODE_LOCAL，没有 OCR 路由是 OCR_ROUTE_MISSING：
- 跳过其中几页时，告警和 OCR 阶段被网关拒绝时一样：ocr_skipped_pages:… 加 ocr_rejected:<原因码>；
- 没有可用的文字时整份失败：仅本地模式报 OCR_REQUIRED，没有 OCR 路由报 OCR_UNAVAILABLE。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.knowledge.enums import ParseMode
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.ir import ParsedDocument

__all__ = [
    "LOCAL_MODE_REASON",
    "NO_ROUTE_REASON",
    "ParseDecision",
    "decide",
    "rejected_warning",
    "skipped_pages_warning",
]

SKIPPED_PAGES_WARNING = "ocr_skipped_pages"
REJECTED_WARNING = "ocr_rejected"
# 不调 OCR 的原因码，写进 ocr_rejected:<原因码>；网关拒绝的原因码见 ocr_gateway.REJECTION_CODES
LOCAL_MODE_REASON = "PARSE_MODE_LOCAL"
# 知识库和配置里都没有 OCR 路由：解析时就没有，在这里记下；解析之后才被改掉的，OCR 阶段记
NO_ROUTE_REASON = "OCR_ROUTE_MISSING"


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


def rejected_warning(reason: str) -> str:
    return f"{REJECTED_WARNING}:{reason}"


def _without_ocr(parsed: ParsedDocument, error: DocumentErrorCode, reason: str) -> ParseDecision:
    """有页要 OCR 却不调：全部页都要 OCR（或本地没有文字）时以 error 失败，否则跳过这些页并告警。"""
    all_pages = parsed.page_count is not None and len(parsed.ocr_pages) >= parsed.page_count
    if all_pages or not parsed.blocks:
        return ParseDecision((), False, error, parsed.warnings)
    skipped = (skipped_pages_warning(parsed.ocr_pages), rejected_warning(reason))
    return ParseDecision((), False, None, (*parsed.warnings, *skipped))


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
    if not parsed.ocr_pages:
        return ParseDecision((), False, None, parsed.warnings)
    if mode is ParseMode.LOCAL:
        return _without_ocr(parsed, DocumentErrorCode.OCR_REQUIRED, LOCAL_MODE_REASON)
    if not ocr_available:
        return _without_ocr(parsed, DocumentErrorCode.OCR_UNAVAILABLE, NO_ROUTE_REASON)
    return ParseDecision(parsed.ocr_pages, False, None, parsed.warnings)
