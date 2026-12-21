"""百度文档解析结果 JSON → ParsedLayoutBlock（docs/design/knowledge-v1.md 第 4.5 节的类型映射）。

结果字段（pages[].layouts[]、tables[]、page_num 从 0 开始）按官方文档：
- PaddleOCR-VL：https://cloud.baidu.com/doc/OCR/s/7mh8u7ruk
- Unlimited-OCR：https://cloud.baidu.com/doc/OCR/s/fmr1p39gb

图片块（image、chart）带上区域：layouts[].position 是 [x, y, w, h]（左上角加宽高），按
pages[].meta 的 page_width、page_height 换算成 0–1 的比例。文档没写死单位，所以只按比例用；
meta 缺失或数值不对时这一块不给区域。header_image、footer_image 是页眉页脚里的 logo 一类，
按页眉页脚归类：和本地解析一样不登记页眉页脚里的图（knowledge-figures-v1.md 第 3.1 节）。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.model_hub.domain.multimodal_ir import LayoutKind, ParsedLayoutBlock

__all__ = ["BaiduResultFormatError", "normalize_baidu_result"]

type _Region = tuple[float, float, float, float]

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
    "header_image": LayoutKind.HEADER,
    "footer_image": LayoutKind.FOOTER,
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
_POSITION_FIELDS = 4  # position 是 [x, y, w, h]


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


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _page_size(page: Mapping[str, Any]) -> tuple[float, float] | None:
    """pages[].meta 的页宽、页高；缺失、不是数或不为正时为 None。"""
    meta = page.get("meta")
    if not isinstance(meta, Mapping):
        return None
    width, height = _number(meta.get("page_width")), _number(meta.get("page_height"))
    if width is None or height is None or width <= 0 or height <= 0:
        return None
    return width, height


def _position(raw: object) -> _Region | None:
    if not isinstance(raw, list | tuple) or len(raw) != _POSITION_FIELDS:
        return None
    x, y, w, h = (_number(item) for item in raw)
    if x is None or y is None or w is None or h is None:
        return None
    return x, y, w, h


def _clamp(value: float) -> float:
    return min(max(value, 0.0), 1.0)


def _region(raw: object, size: tuple[float, float] | None) -> _Region | None:
    """[x, y, w, h] 按页宽、页高换成 (x0, y0, x1, y1) 的比例，夹到 0–1；夹完面积为 0 时为 None。"""
    position = _position(raw)
    if position is None or size is None:
        return None
    (x, y, w, h), (width, height) = position, size
    x0, y0 = _clamp(x / width), _clamp(y / height)
    x1, y1 = _clamp((x + w) / width), _clamp((y + h) / height)
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def _layout_block(
    layout: Mapping[str, Any],
    page_index: int,
    tables: Mapping[str, str],
    size: tuple[float, float] | None,
) -> ParsedLayoutBlock | None:
    layout_type = str(layout.get("type") or "").strip().lower()
    kind = _KIND_BY_TYPE.get(layout_type, LayoutKind.OTHER)
    text = str(layout.get("text") or "")
    if kind == LayoutKind.TABLE:
        # 表格的 layouts[].text 为空，Markdown 在 tables[] 里按 layout_id 对应
        text = tables.get(str(layout.get("layout_id")), "") or text
    text = text.strip()
    if kind == LayoutKind.IMAGE:
        region = _region(layout.get("position"), size)
        return ParsedLayoutBlock(page_index, kind, text, region=region)
    if not text:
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
    size = _page_size(page)
    blocks: list[ParsedLayoutBlock] = []
    for layout in layouts:
        if isinstance(layout, Mapping):
            block = _layout_block(layout, page_index, tables, size)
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
