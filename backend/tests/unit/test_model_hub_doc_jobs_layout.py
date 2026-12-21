"""百度结果 JSON 归一化：类型映射表、标题层级、表格 Markdown、页序号与异常结构。"""

from __future__ import annotations

from typing import Any

import pytest

from app.model_hub.adapters.baidu_doc_layout import BaiduResultFormatError, normalize_baidu_result
from app.model_hub.domain import LayoutKind, ParsedLayoutBlock

pytestmark = pytest.mark.unit

_EXPECTED_KINDS = {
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
    "seal": LayoutKind.OTHER,
    "brand_new_type": LayoutKind.OTHER,
}


def _page(layouts: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"layouts": layouts, **extra}


@pytest.mark.parametrize(("upstream_type", "kind"), sorted(_EXPECTED_KINDS.items()))
def test_type_mapping_follows_design_table(upstream_type: str, kind: LayoutKind) -> None:
    blocks, pages = normalize_baidu_result(
        {"pages": [_page([{"type": upstream_type, "text": "x"}])]}
    )
    assert pages == 1
    assert [b.kind for b in blocks] == [kind]


@pytest.mark.parametrize(
    ("upstream_type", "sub_type", "level"),
    [
        ("doc_title", "title_4", 1),
        ("title", None, 1),
        ("title", "title_2", 2),
        ("paragraph_title", None, 2),
        ("paragraph_title", "", 2),
        ("paragraph_title", "title_3", 3),
        ("paragraph_title", "level_9", 6),
        ("paragraph_title", "title_0", 1),
    ],
)
def test_title_levels(upstream_type: str, sub_type: str | None, level: int) -> None:
    layout = {"type": upstream_type, "sub_type": sub_type, "text": "标题"}
    blocks, _ = normalize_baidu_result({"pages": [_page([layout])]})
    assert blocks == (ParsedLayoutBlock(0, LayoutKind.TITLE, "标题", level=level),)


def test_table_markdown_joined_by_layout_id_and_empty_blocks_dropped() -> None:
    page = _page(
        [
            {"layout_id": "t-1", "type": "table", "text": ""},
            {"layout_id": "t-2", "type": "table", "text": ""},
            {"layout_id": "x-1", "type": "text", "text": "   "},
            {"layout_id": "i-1", "type": "image", "text": ""},
            "不是对象",
        ],
        tables=[
            {"layout_id": "t-1", "markdown": "| a |\n| --- |\n| 1 |"},
            {"layout_id": "t-2", "markdown": ""},
            {"markdown": "没有 layout_id 的表格忽略"},
        ],
    )
    blocks, _ = normalize_baidu_result({"pages": [page]})
    assert blocks == (
        ParsedLayoutBlock(0, LayoutKind.TABLE, "| a |\n| --- |\n| 1 |"),
        ParsedLayoutBlock(0, LayoutKind.IMAGE, ""),
    )


def test_page_index_prefers_page_num_and_falls_back_to_position() -> None:
    document = {
        "pages": [
            _page([{"type": "text", "text": "甲"}], page_num=0),
            _page([{"type": "text", "text": "乙"}]),
            _page([{"type": "text", "text": "丙"}], page_num=True),
            _page([{"type": "text", "text": "丁"}], page_num=7),
            "坏页",
        ]
    }
    blocks, pages = normalize_baidu_result(document)
    assert pages == len(document["pages"])
    assert [(b.page_index, b.text) for b in blocks] == [(0, "甲"), (1, "乙"), (2, "丙"), (7, "丁")]


@pytest.mark.parametrize("document", [None, [], {"pages": None}, {"pages": {"0": {}}}, {}])
def test_missing_pages_array_is_format_error(document: object) -> None:
    with pytest.raises(BaiduResultFormatError):
        normalize_baidu_result(document)


def test_empty_pages_is_valid_zero_page_result() -> None:
    assert normalize_baidu_result({"pages": []}) == ((), 0)
