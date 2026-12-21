"""百度结果 JSON 归一化：类型映射表、标题层级、表格 Markdown、页序号、图片区域与异常结构。"""

from __future__ import annotations

from typing import Any

import pytest

from app.model_hub.adapters.baidu_doc_layout import BaiduResultFormatError, normalize_baidu_result
from app.model_hub.domain import LayoutKind, ParsedLayoutBlock

pytestmark = pytest.mark.unit

A4_META = {"page_width": 595, "page_height": 842}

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
    # 页眉页脚里的 logo 一类：和页眉页脚一起丢掉，不当正文图裁
    "header_image": LayoutKind.HEADER,
    "footer_image": LayoutKind.FOOTER,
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


# ---------------------------------------------------------------- 图片区域


def _regions(layouts: list[dict[str, Any]], **page: Any) -> list[tuple[float, ...] | None]:
    blocks, _ = normalize_baidu_result({"pages": [_page(layouts, **page)]})
    return [block.region for block in blocks]


def test_image_and_chart_regions_are_page_ratios() -> None:
    layouts = [
        {"type": "chart", "text": "", "position": [119, 421, 357, 210.5]},
        {"type": "image", "text": "", "position": [0, 0, 595, 842]},
        {"type": "text", "text": "正文不带区域", "position": [0, 0, 595, 100]},
    ]
    assert _regions(layouts, meta=A4_META) == [(0.2, 0.5, 0.8, 0.75), (0.0, 0.0, 1.0, 1.0), None]


def test_region_units_follow_meta_not_points() -> None:
    """单位只看 meta：上游按像素给坐标、meta 也是像素时，比例不变。"""
    layout = {"type": "image", "text": "", "position": [238, 842, 714, 421]}
    assert _regions([layout], meta={"page_width": 1190, "page_height": 1684}) == [
        (0.2, 0.5, 0.8, 0.75)
    ]


@pytest.mark.parametrize(
    "meta",
    [
        None,
        [],
        {},
        {"page_width": 595},
        {"page_width": 0, "page_height": 842},
        {"page_width": -595, "page_height": 842},
        {"page_width": "595", "page_height": "842"},
        {"page_width": True, "page_height": 842},
        {"page_width": float("nan"), "page_height": 842},
        {"page_width": float("inf"), "page_height": 842},
    ],
)
def test_image_without_usable_meta_keeps_block_without_region(meta: object) -> None:
    layout = {"type": "image", "text": "", "position": [119, 421, 357, 210.5]}
    extra = {} if meta is None else {"meta": meta}
    blocks, _ = normalize_baidu_result({"pages": [_page([layout], **extra)]})
    assert blocks == (ParsedLayoutBlock(0, LayoutKind.IMAGE, ""),)


@pytest.mark.parametrize(
    "position",
    [
        None,
        "0,0,10,10",
        [1, 2, 3],
        [1, 2, 3, 4, 5],
        [1, 2, "3", 4],
        [1, None, 3, 4],
        [1, True, 3, 4],
    ],
)
def test_malformed_position_gives_no_region(position: object) -> None:
    assert _regions([{"type": "image", "text": "", "position": position}], meta=A4_META) == [None]


def test_region_is_clamped_to_the_page() -> None:
    layout = {"type": "image", "text": "", "position": [-59.5, 800, 1190, 100]}
    [region] = _regions([layout], meta=A4_META)
    assert region == pytest.approx((0.0, 800 / 842, 1.0, 1.0))


@pytest.mark.parametrize(
    "position",
    [
        [100, 100, 0, 50],  # 宽为 0
        [100, 100, 50, 0],  # 高为 0
        [100, 100, -50, 50],  # 宽为负
        [700, 100, 50, 50],  # 整块在页面右边之外，夹完宽为 0
        [100, -200, 50, 100],  # 整块在页面上边之外
    ],
)
def test_zero_area_region_is_none(position: list[float]) -> None:
    assert _regions([{"type": "image", "text": "", "position": position}], meta=A4_META) == [None]


def test_header_and_footer_images_are_dropped_not_cropped() -> None:
    layouts = [
        {"type": "header_image", "text": "", "position": [0, 0, 100, 40]},
        {"type": "footer_image", "text": "", "position": [0, 800, 100, 40]},
        {"type": "image", "text": "", "position": [119, 421, 357, 210.5]},
    ]
    blocks, _ = normalize_baidu_result({"pages": [_page(layouts, meta=A4_META)]})
    assert blocks == (ParsedLayoutBlock(0, LayoutKind.IMAGE, "", region=(0.2, 0.5, 0.8, 0.75)),)


@pytest.mark.parametrize("document", [None, [], {"pages": None}, {"pages": {"0": {}}}, {}])
def test_missing_pages_array_is_format_error(document: object) -> None:
    with pytest.raises(BaiduResultFormatError):
        normalize_baidu_result(document)


def test_empty_pages_is_valid_zero_page_result() -> None:
    assert normalize_baidu_result({"pages": []}) == ((), 0)
