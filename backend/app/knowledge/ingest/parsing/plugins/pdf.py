"""PDF 插件：pypdfium2 逐页取文本层；取不出文字的页记进 ocr_pages，送不送 OCR 由解析计划决定。

另外给 OCR 阶段提供按页切出子 PDF（build_sub_pdf）、取页数（page_count）和按页渲染
（render_pages，裁 OCR 页上的图片区域用）。
PDFium 不是线程安全的，本模块对它的调用都放在同一把锁里；文档、页对象用完立即 close，
不等垃圾回收，几千页的文件也不会把内存攒满。
有文字层的页登记页上的图片对象（含 Form XObject 里的），排在这一页的文字块之后；
扫描页本身就是一张图，交给 OCR，不在这里取图。
文本层没有标题信息：编号标题行（「一、」「1.1」等，numbered_headings.py）单独成标题块；
整份是幻灯片时，每页再取一行作 1 级的页标题（slides.py），编号标题从 2 级排起。
这些都要全部页读完才定（用了哪几种编号、是不是幻灯片、哪些行是页眉页脚），所以先逐页取文字、
登记图片，最后再排块，图片的位置按页回填。
"""

from __future__ import annotations

import io
import logging
import re
import threading
from collections.abc import Generator, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import replace
from typing import Any

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.figures import FigureCollector, classify_size
from app.knowledge.ingest.parsing.ir import (
    Block,
    BlockKind,
    FigureNote,
    FigureSkip,
    ParsedDocument,
)
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits, TextBudget
from app.knowledge.ingest.parsing.numbered_headings import (
    NumberKind,
    split_numbered_headings,
    with_heading_levels,
)
from app.knowledge.ingest.parsing.slides import (
    LANDSCAPE_RATIO,
    PageText,
    is_slide_deck,
    repeated_lines,
    split_title,
)

__all__ = ["MIN_TEXT_CHARS", "PdfPlugin", "build_sub_pdf", "page_count", "render_pages"]

logger = logging.getLogger(__name__)

MIN_TEXT_CHARS = 20  # 去掉空白后不足这么多字的页，按扫描页处理
_MAGIC = b"%PDF-"
_MAGIC_WINDOW = 1024  # 阅读器容忍文件头前有少量垃圾字节，在开头 1 KiB 里找 %PDF-
# 有用户密码，或用了 PDFium 不支持的加密方式
_ENCRYPTED_ERRORS = frozenset({pdfium_c.FPDF_ERR_PASSWORD, pdfium_c.FPDF_ERR_SECURITY})
_PDFIUM_LOCK = threading.Lock()
_BLANK_LINES = re.compile(r"\n[ \t\f\v]*\n+")
_WHITESPACE = re.compile(r"\s+")
_IMAGE_OBJECTS = (pdfium_c.FPDF_PAGEOBJ_IMAGE,)
_SLIDE_TITLE_LEVEL = 1
_SLIDE_NUMBERED_TOP = 2  # 幻灯片的编号标题排在页标题下面


class PdfPlugin:
    name = "pdf"
    extensions = frozenset({".pdf"})

    def matches(self, head: bytes) -> bool:
        return _MAGIC in head[:_MAGIC_WINDOW]

    def parse(self, data: bytes, *, filename: str, limits: ParseLimits) -> ParsedDocument:
        _ = filename
        try:
            with _PDFIUM_LOCK, _opened(data) as pdf:
                return _extract(pdf, limits)
        except ParseError:
            raise
        except Exception as exc:
            logger.warning("PDF 解析失败", exc_info=True)
            raise ParseError(DocumentErrorCode.PARSE_FAILED, "无法解析这个 PDF 文件") from exc


def page_count(data: bytes) -> int:
    """PDF 的页数。打不开时抛 ParseError：有打开密码为 ENCRYPTED_FILE，其余为 PARSE_FAILED。"""
    with _PDFIUM_LOCK, _opened(data) as pdf:
        return len(pdf)


def build_sub_pdf(data: bytes, pages: Sequence[int]) -> bytes:
    """按 pages 给出的顺序（页码从 1 开始）抽页另存成新 PDF，供 OCR 拆分作业。

    调用方传升序页码，子 PDF 就保持原文顺序；子 PDF 第 i 页（从 0 开始）对应原文 pages[i]。
    pages 为空或页码越界是调用方的错，抛 ValueError；PDF 打不开或另存失败抛 ParseError。
    """
    if not pages:
        raise ValueError("页码列表不能为空")
    with _PDFIUM_LOCK, _opened(data) as source:
        _check_page_numbers(pages, len(source))
        try:
            return _copy_pages(source, [page - 1 for page in pages])
        except pdfium.PdfiumError as exc:
            logger.warning("PDF 拆页失败", exc_info=True)
            raise ParseError(DocumentErrorCode.PARSE_FAILED, "无法拆分这个 PDF 文件") from exc


def render_pages(
    data: bytes, pages: Sequence[int], *, scale: float, max_side: int
) -> Generator[tuple[int, Image.Image | None]]:
    """按 pages 的顺序逐页渲染成 RGB 图（页码从 1 开始），裁 OCR 页上的图片区域用。

    倍率固定为 scale，页面长边超过 max_side 像素时整页按比例缩小：只取决于页面尺寸（已按
    /Rotate 转正），同一文件每次渲染出同样的像素。迭代期间一直持有 PDFium 的锁：调用方在同一个
    线程里处理完一页再取下一页，中途不调本模块的其他函数，用完 close。某一页渲染出错时给 None。
    页码越界抛 ValueError，打不开抛 ParseError。
    """
    with _PDFIUM_LOCK, _opened(data) as pdf:
        _check_page_numbers(pages, len(pdf))
        for number in pages:
            yield number, _render_page(pdf, number, scale=scale, max_side=max_side)


def _render_page(pdf: Any, number: int, *, scale: float, max_side: int) -> Image.Image | None:
    try:
        with closing(pdf[number - 1]) as page:
            width, height = page.get_size()
            factor = min(scale, max_side / max(width, height, 1))
            with closing(page.render(scale=factor)) as bitmap:
                image: Image.Image = bitmap.to_pil()
                return image.convert("RGB")  # 拷一份：位图关掉之后照样能用
    except Exception:  # 页面内容和原文件一样不可信，PDFium、Pillow 报什么错都有可能
        logger.warning("PDF 第 %d 页渲染失败", number, exc_info=True)
        return None


@contextmanager
def _opened(data: bytes) -> Iterator[Any]:
    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise _open_error(exc) from exc
    try:
        yield pdf
    finally:
        pdf.close()


def _open_error(exc: Any) -> ParseError:
    if getattr(exc, "err_code", None) in _ENCRYPTED_ERRORS:
        return ParseError(DocumentErrorCode.ENCRYPTED_FILE, "PDF 设置了打开密码")
    logger.warning("PDF 打不开", exc_info=exc)
    return ParseError(DocumentErrorCode.PARSE_FAILED, "PDF 文件已损坏，无法打开")


def _extract(pdf: Any, limits: ParseLimits) -> ParsedDocument:
    count = len(pdf)
    limits.check_pages(count)
    budget = TextBudget(limits)
    pages: list[PageText] = []
    ocr_pages: list[int] = []
    figures = FigureCollector(limits)
    for number in range(1, count + 1):
        with closing(pdf[number - 1]) as page:  # 每页只加载一次：文字和图片都从这一页对象取
            text = _page_text(page)
            if len(_WHITESPACE.sub("", text)) < MIN_TEXT_CHARS:
                ocr_pages.append(number)
                continue
            # 按每页原文边读边扣：超过上限立刻停，不把几千页的文字都攒下来再判断
            pages.append(PageText(number, budget.take(text), _is_landscape(page)))
            _page_figures(page, number, figures, position=0)  # 位置等排好块再按页回填
    slides = is_slide_deck(pages)
    blocks, ends = _layout(pages, slides=slides)
    return ParsedDocument(
        blocks=blocks,
        page_count=count,
        ocr_pages=tuple(ocr_pages),
        figures=tuple(_placed(note, ends) for note in figures.finish()),
        page_titles=slides,
        figure_images=figures.kept_images(),
    )


def _is_landscape(page: Any) -> bool:
    width, height = page.get_size()
    return bool(width >= height * LANDSCAPE_RATIO)


def _layout(pages: Sequence[PageText], *, slides: bool) -> tuple[tuple[Block, ...], dict[int, int]]:
    """按页排块，返回（块，每页最后一个块之后的下标）。

    幻灯片每页的页标题单独成 1 级标题块（认得出的话），编号标题从 2 级排起；其余文档只认编号标题。
    """
    repeated = repeated_lines(pages) if slides else frozenset()
    blocks: list[Block] = []
    numbered: dict[int, NumberKind] = {}  # 编号标题块的下标 → 编号种类
    ends: dict[int, int] = {}
    for page in pages:
        pieces = _slide_blocks(page, repeated) if slides else _text_blocks(page.text, page.number)
        for kind, block in pieces:
            if kind is not None:
                numbered[len(blocks)] = kind
            blocks.append(block)
        ends[page.number] = len(blocks)
    top = _SLIDE_NUMBERED_TOP if slides else 1
    return tuple(with_heading_levels(blocks, numbered, top=top)), ends


def _slide_blocks(
    page: PageText, repeated: frozenset[str]
) -> list[tuple[NumberKind | None, Block]]:
    """幻灯片的一页：标题前的行（页眉、页码）、页标题、其余文字，顺序和文本层一致。"""
    parts = split_title(page.text, repeated)
    if parts is None:
        return _text_blocks(page.text, page.number)
    before, title, after = parts
    heading = Block(BlockKind.HEADING, title, _SLIDE_TITLE_LEVEL, page.number)
    return [
        *_text_blocks(before, page.number),
        (None, heading),
        *_text_blocks(after, page.number),
    ]


def _placed(note: FigureNote, ends: Mapping[int, int]) -> FigureNote:
    """图片排在所在页的文字块之后：位置是这一页最后一个块之后的下标。"""
    end = ends.get(note.page) if note.page is not None else None
    return note if end is None else replace(note, position=end)


def _page_text(page: Any) -> str:
    with closing(page.get_textpage()) as textpage:
        text = str(textpage.get_text_bounded())  # 比 get_text_range 多支持 BMP 以外的字
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _page_figures(page: Any, number: int, figures: FigureCollector, *, position: int) -> None:
    """登记一页上的图片对象。取图出错的记 broken，每页只记一条日志，不让整份 PDF 失败。"""
    error: Exception | None = None
    for image in page.get_objects(filter=_IMAGE_OBJECTS):
        try:
            found = _image_bytes(image, figures)
        except Exception as exc:  # 图片和原文件一样不可信，PDFium、Pillow 报什么错都有可能
            error, found = exc, FigureSkip.BROKEN
        finally:
            image.close()
        if isinstance(found, FigureSkip):
            figures.add_skipped(found, position=position, page=number)
        else:
            figures.add_image(found, position=position, page=number)
    if error is not None:
        logger.warning("PDF 第 %d 页有图片取不出来", number, exc_info=error)


def _image_bytes(image: Any, figures: FigureCollector) -> bytes | FigureSkip:
    """先看像素尺寸（不解码），能下结论的、检查满额后的都不取字节。"""
    skip = classify_size(*image.get_px_size(), max_pixels=figures.limits.figure_max_pixels)
    if skip is not None:
        return skip
    if figures.saturated:
        return FigureSkip.OVER_LIMIT
    buffer = io.BytesIO()
    image.extract(buffer)  # JPEG 原样取出，其余解码后重新编码成 PNG
    return buffer.getvalue()


def _paragraphs(text: str) -> list[str]:
    parts = (part.strip() for part in _BLANK_LINES.split(text))
    return [part for part in parts if part]


def _text_blocks(text: str, page: int) -> list[tuple[NumberKind | None, Block]]:
    """一页的文字块：按空行分段，段里的编号标题行单独成标题块（层级先不填）。"""
    pieces = [piece for part in _paragraphs(text) for piece in split_numbered_headings(part)]
    blocks: list[tuple[NumberKind | None, Block]] = []
    for kind, piece in pieces:
        block_kind = BlockKind.PARAGRAPH if kind is None else BlockKind.HEADING
        blocks.append((kind, Block(block_kind, piece, page=page)))
    return blocks


def _check_page_numbers(pages: Sequence[int], count: int) -> None:
    invalid = [page for page in pages if not 1 <= page <= count]
    if invalid:
        raise ValueError(f"页码超出范围 1–{count}: {invalid}")


def _copy_pages(source: Any, indexes: list[int]) -> bytes:
    with closing(pdfium.PdfDocument.new()) as target:
        target.import_pages(source, pages=indexes)
        buffer = io.BytesIO()
        target.save(buffer)
    return buffer.getvalue()
