"""百度文档解析结果 JSON → ParsedLayoutBlock（docs/design/knowledge-v1.md 第 4.5 节的类型映射）。

结果字段（pages[].layouts[]、tables[]、page_num 从 0 开始）按官方文档：
- PaddleOCR-VL：https://cloud.baidu.com/doc/OCR/s/7mh8u7ruk
- Unlimited-OCR：https://cloud.baidu.com/doc/OCR/s/fmr1p39gb
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.model_hub.domain.multimodal_ir import LayoutKind, ParsedLayoutBlock

__all__ = ["BaiduResultFormatError", "normalize_baidu_result"]

_KIND_BY_TYPE: dict[str, LayoutKind] = {
    "doc_title": LayoutKind.TITLE,
    "title": LayoutKind.TITLE,
    "paragraph_title": LayoutKind.TITLE,
    "text": LayoutKind.TEXT,
    "content": LayoutKind.TEXT,
    "abstract": LayoutKind.TEXT,
    "aside_text": LayoutKind.TEXT,
    "reference_content": LayoutKind.TEXT,
    "ref_text": LayoutKind.TEXT,
    "vertical_text": LayoutKind.TEXT,
    "table": LayoutKind.TABLE,
    "display_formula": LayoutKind.FORMULA,
    "equation": LayoutKind.FORMULA,
    "algorithm": LayoutKind.CODE,
    "figure_title": LayoutKind.CAPTION,
    "image_caption": LayoutKind.CAPTION,
    "table_caption": LayoutKind.CAPTION,
    "image_footnote": LayoutKind.CAPTION,
    "vision_footnote": LayoutKind.CAPTION,
    "image": LayoutKind.IMAGE,
    "chart": LayoutKind.IMAGE,
    "header_image": LayoutKind.IMAGE,
    "footer_image": LayoutKind.IMAGE,
    "header": LayoutKind.HEADER,
    "footer": LayoutKind.FOOTER,
    "number": LayoutKind.FOOTER,
    "page_number": LayoutKind.FOOTER,
    "footnote": LayoutKind.FOOTER,
    "page_footnote": LayoutKind.FOOTER,
}
# doc_title 固定一级；title（Unlimited-OCR）与 paragraph_title（PaddleOCR-VL）的层级写在 sub_type 里
_FIXED_TITLE_LEVELS = {"doc_title": 1}
_DEFAULT_TITLE_LEVELS = {"title": 1, "paragraph_title": 2}
_MIN_TITLE_LEVEL = 1
_MAX_TITLE_LEVEL = 6
_LAST_NUMBER = re.compile(r"(\d+)\D*$")


class BaiduResultFormatError(ValueError):
    """结果 JSON 缺少 pages 数组等必需结构。"""


def _title_level(layout_type: str, sub_type: object) -> int:
    fixed = _FIXED_TITLE_LEVELS.get(layout_type)
    if fixed is not None:
        return fixed
    default = _DEFAULT_TITLE_LEVELS.get(layout_type, _MIN_TITLE_LEVEL)
    match = _LAST_NUMBER.search(sub_type) if isinstance(sub_type, str) else None
    if match is None:
        return default
    return min(_MAX_TITLE_LEVEL, max(_MIN_TITLE_LEVEL, int(match.group(1))))


def _table_markdown(page: Mapping[str, Any]) -> dict[str, str]:
    tables = page.get("tables")
    if not isinstance(tables, list):
        return {}
    return {
        str(item.get("layout_id")): str(item.get("markdown") or "")
        for item in tables
        if isinstance(item, Mapping) and item.get("layout_id") is not None
    }


def _layout_block(
    layout: Mapping[str, Any],
    page_index: int,
    tables: Mapping[str, str],
) -> ParsedLayoutBlock | None:
    layout_type = str(layout.get("type") or "").strip().lower()
    kind = _KIND_BY_TYPE.get(layout_type, LayoutKind.OTHER)
    text = str(layout.get("text") or "")
    if kind == LayoutKind.TABLE:
        # 表格的 layouts[].text 为空，Markdown 在 tables[] 里按 layout_id 对应
        text = tables.get(str(layout.get("layout_id")), "") or text
    text = text.strip()
    if not text and kind != LayoutKind.IMAGE:
        return None
    level = _title_level(layout_type, layout.get("sub_type")) if kind == LayoutKind.TITLE else 0
    return ParsedLayoutBlock(page_index=page_index, kind=kind, text=text, level=level)


def _page_index(page: Mapping[str, Any], position: int) -> int:
    raw = page.get("page_num")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    return position


def _page_blocks(page: Mapping[str, Any], position: int) -> list[ParsedLayoutBlock]:
    layouts = page.get("layouts")
    if not isinstance(layouts, list):
        return []
    page_index = _page_index(page, position)
    tables = _table_markdown(page)
    blocks: list[ParsedLayoutBlock] = []
    for layout in layouts:
        if isinstance(layout, Mapping):
            block = _layout_block(layout, page_index, tables)
            if block is not None:
                blocks.append(block)
    return blocks


def normalize_baidu_result(document: object) -> tuple[tuple[ParsedLayoutBlock, ...], int]:
    """返回（版面块，页数）；结构不对时抛 BaiduResultFormatError。"""
    pages: Sequence[object] | None = None
    if isinstance(document, Mapping):
        raw_pages = document.get("pages")
        pages = raw_pages if isinstance(raw_pages, list) else None
    if pages is None:
        raise BaiduResultFormatError("解析结果缺少 pages 数组")
    blocks: list[ParsedLayoutBlock] = []
    for position, page in enumerate(pages):
        if isinstance(page, Mapping):
            blocks.extend(_page_blocks(page, position))
    return tuple(blocks), len(pages)
