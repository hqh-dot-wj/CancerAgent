"""图片描述插回原文、figures.json、blocks.json v2 和解析侧的衔接。

对应 knowledge-figures-v1.md 第 2、5.5、6 节。
"""

from __future__ import annotations

import json

import pytest

from app.core.storage import parsed_figure_key, parsed_figures_key
from app.knowledge import task_names
from app.knowledge.enums import DocumentStage
from app.knowledge.ingest.cleaning import clean
from app.knowledge.ingest.figure_store import next_stage_after, wanted_figures
from app.knowledge.ingest.figures.insert import describable, describe_blocks
from app.knowledge.ingest.figures.state import (
    DescriptionKind,
    FigureItem,
    FiguresFile,
    FigureStatus,
    SkipReason,
    dump_figures,
    load_figures,
)
from app.knowledge.ingest.parse_stage import with_figure_warnings
from app.knowledge.ingest.parsing import (
    Block,
    BlockKind,
    ParsedDocument,
    dump_blocks,
    load_blocks,
    render_markdown,
)
from app.knowledge.ingest.parsing.ir import FigureNote, FigureSkip

pytestmark = pytest.mark.unit

SHOT = "a" * 64
FLOW = "b" * 64
CHART = "c" * 64
GONE = "d" * 64


def _figure(digest: str, page: int | None = None) -> Block:
    return Block(BlockKind.FIGURE, "", page=page, figure=digest)


def _described(kind: DescriptionKind, title: str, content: str) -> FigureItem:
    return FigureItem(FigureStatus.DESCRIBED, kind=kind, title=title, content=content)


ITEMS = {
    SHOT: _described(
        DescriptionKind.DIAGRAM, "发布按钮位置", "先点右上角「发布」，再选「草稿箱」。"
    ),
    FLOW: _described(DescriptionKind.TEXT, "", "1. 登录\n2. 选择对标账号"),
    CHART: _described(
        DescriptionKind.CHART,
        "季度营收",
        "| 季度 | 营收 |\n| --- | --- |\n| Q1 | 约 120 |\n\n营收逐季上升。",
    ),
    GONE: FigureItem(FigureStatus.FAILED, error="MODEL_UPSTREAM_UNAVAILABLE"),
}


# ---------------------------------------------------------------- 插回原文


def test_described_figures_become_paragraphs_in_place() -> None:
    blocks = (
        Block(BlockKind.HEADING, "发布", level=1),
        Block(BlockKind.PARAGRAPH, "打开后台。"),
        _figure(SHOT),
        Block(BlockKind.PARAGRAPH, "确认无误后提交。"),
    )
    result = describe_blocks(blocks, ITEMS)
    assert [block.kind for block in result] == [
        BlockKind.HEADING,
        BlockKind.PARAGRAPH,
        BlockKind.PARAGRAPH,
        BlockKind.PARAGRAPH,
        BlockKind.PARAGRAPH,
    ]
    # 标题行单独成块，正文另起一块
    assert [block.text for block in result[2:4]] == [
        "[图] 发布按钮位置",
        "先点右上角「发布」，再选「草稿箱」。",
    ]
    assert all(block.kind is not BlockKind.FIGURE for block in result)


def test_caption_is_merged_and_tables_stay_whole() -> None:
    blocks = (
        Block(BlockKind.PARAGRAPH, "见下图。", page=3),
        _figure(CHART, page=3),
        Block(BlockKind.CAPTION, "图 2 季度营收", page=3),
        Block(BlockKind.PARAGRAPH, "下一节。", page=3),
    )
    result = describe_blocks(blocks, ITEMS)
    kinds = [block.kind for block in result]
    # 正文以表格开头：标题行记成 CAPTION，分段时和表格同一段（chunking 的表题规则）
    assert kinds == [
        BlockKind.PARAGRAPH,
        BlockKind.CAPTION,
        BlockKind.TABLE,
        BlockKind.PARAGRAPH,
        BlockKind.PARAGRAPH,
    ]
    assert result[1].text == "[图表] 图 2 季度营收"  # 图注已包含标题，只留图注
    assert result[2].text.startswith("| 季度 | 营收 |") and result[2].page == 3
    assert result[3].text == "营收逐季上升。"
    # 原来的图注块并进了描述的标题行
    assert [b.text for b in result if b.kind is BlockKind.CAPTION] == ["[图表] 图 2 季度营收"]


def test_cleaned_caption_still_matches_the_title() -> None:
    """图注在插回之前已经清洗过（NFKC），模型给的标题没有：全角冒号不挡住包含关系。"""
    item = _described(DescriptionKind.CHART, "图 2：季度营收", "营收逐季上升。")
    blocks = (_figure(CHART), Block(BlockKind.CAPTION, "图 2:季度营收"))
    assert describe_blocks(blocks, {CHART: item})[0].text == "[图表] 图 2：季度营收"


def test_caption_before_the_figure_is_used_when_none_follows() -> None:
    blocks = (Block(BlockKind.CAPTION, "图 1 流程"), _figure(FLOW))
    result = describe_blocks(blocks, ITEMS)
    assert [block.text for block in result] == ["[图] 图 1 流程", "1. 登录", "2. 选择对标账号"]


def test_caption_that_is_not_the_title_goes_in_brackets_after_it() -> None:
    blocks = (_figure(CHART, page=1), Block(BlockKind.CAPTION, "数据来源：聚源", page=1))
    result = describe_blocks(blocks, ITEMS)
    assert result[0].text == "[图表] 季度营收（数据来源：聚源）"


def test_title_and_lines_stay_apart_after_cleaning() -> None:
    """清洗会把不以句末标点结尾的行和下一行接起来：标题、正文各行分块后不受影响。"""
    listing = _described(DescriptionKind.TEXT, "文件列表", "报销制度\n差旅标准")
    blocks = (_figure(SHOT), Block(BlockKind.CAPTION, "数据来源：聚源"))
    cleaned = clean(describe_blocks(blocks, {SHOT: listing}))
    assert [block.text for block in cleaned] == [
        "[图] 文件列表(数据来源:聚源)",  # 清洗做 NFKC，全角括号、冒号变半角
        "报销制度",
        "差旅标准",
    ]


def test_undescribed_and_decorative_figures_are_dropped() -> None:
    decorative = {
        **ITEMS,
        FLOW: _described(DescriptionKind.DECORATIVE, "", ""),
        SHOT: FigureItem(FigureStatus.SKIPPED, reason=SkipReason.OVER_LIMIT),
    }
    blocks = (
        Block(BlockKind.PARAGRAPH, "正文。"),
        _figure(GONE),
        _figure(FLOW),
        _figure(SHOT),
        _figure("e" * 64),  # figures.json 里没有
        Block(BlockKind.CAPTION, "图 9 未识别"),
    )
    result = describe_blocks(blocks, decorative)
    assert result == (Block(BlockKind.PARAGRAPH, "正文。"), Block(BlockKind.CAPTION, "图 9 未识别"))
    assert not describable(None)
    assert not describable(decorative[FLOW])


def test_repeated_figure_is_described_at_each_place_and_no_figures_is_identity() -> None:
    blocks = (_figure(FLOW), Block(BlockKind.PARAGRAPH, "中间。"), _figure(FLOW))
    result = describe_blocks(blocks, ITEMS)
    # 没有标题也没有图注：标签接在第一行正文前
    assert [block.text for block in result] == [
        "[图] 1. 登录",
        "2. 选择对标账号",
        "中间。",
        "[图] 1. 登录",
        "2. 选择对标账号",
    ]
    plain = (Block(BlockKind.PARAGRAPH, "只有正文。"),)
    assert describe_blocks(plain, {}) == plain


# ---------------------------------------------------------------- figures.json


def test_figures_file_roundtrip_and_compact_items() -> None:
    figures = FiguresFile(
        source="f" * 64,
        started_at=1766300000.5,
        items={
            SHOT: FigureItem(
                FigureStatus.DESCRIBED,
                kind=DescriptionKind.DIAGRAM,
                title="标题",
                content="正文",
                target="@vision",
                model="qwen-vl-max",
                prompt_version=1,
                tokens_in=812,
                tokens_out=260,
                cost_cny=0.0024,
                attempts=1,
            ),
            FLOW: FigureItem(FigureStatus.SKIPPED, reason=SkipReason.OVER_LIMIT),
            GONE: FigureItem(FigureStatus.FAILED, attempts=3, error="MODEL_UPSTREAM_UNAVAILABLE"),
        },
    )
    raw = dump_figures(figures)
    payload = json.loads(raw)
    assert payload["version"] == 1
    assert payload["items"][FLOW] == {"status": "skipped", "reason": "over_limit"}
    assert load_figures(raw) == figures


@pytest.mark.parametrize(
    "raw",
    [b"not json", b'{"version": 9, "source": "x", "started_at": 0, "items": {}}', b"{}"],
)
def test_bad_figures_file_raises_value_error(raw: bytes) -> None:
    with pytest.raises(ValueError, match=r"figures\.json"):
        load_figures(raw)


# ---------------------------------------------------------------- blocks.json v2 与对象键


def test_blocks_v2_keeps_figure_blocks_and_reads_v1() -> None:
    blocks = (Block(BlockKind.PARAGRAPH, "正文", page=1), _figure(SHOT, page=1))
    raw = dump_blocks(ParsedDocument(blocks, 1))
    payload = json.loads(raw)
    assert payload["version"] == 2
    assert payload["blocks"][1] == {"k": "figure", "t": "", "p": 1, "f": SHOT}
    loaded, _ = load_blocks(raw)
    assert loaded.blocks == blocks
    payload["version"] = 1
    payload["blocks"] = payload["blocks"][:1]
    legacy, _ = load_blocks(json.dumps(payload).encode())
    assert legacy.blocks == blocks[:1]
    assert render_markdown(blocks) == f"正文\n\n![](figure:{SHOT[:12]})\n"


def test_figure_keys_validate_the_digest() -> None:
    assert parsed_figure_key("doc1", SHOT) == f"parsed/doc1/figures/{SHOT}"
    assert parsed_figures_key("doc1") == "parsed/doc1/figures.json"
    for bad in ("../x", SHOT.upper(), SHOT[:63]):
        with pytest.raises(ValueError):
            parsed_figure_key("doc1", bad)


# ---------------------------------------------------------------- 解析侧的衔接


def test_wanted_figures_skips_ocr_pages_filtered_and_unkept_images() -> None:
    notes = (
        FigureNote(0, 1, SHOT, None),
        FigureNote(1, 2, FLOW, None),  # 第 2 页送 OCR
        FigureNote(2, 3, FLOW, None),  # 同一张图也出现在第 3 页：要存
        FigureNote(3, 3, CHART, FigureSkip.SMALL),
        FigureNote(4, 3, GONE, None),  # 插件没留字节（超过每份上限）
        FigureNote(5, 1, SHOT, None),
        FigureNote(6, 4, None, FigureSkip.LINKED),
    )
    images = {SHOT: b"1", FLOW: b"2", CHART: b"3"}
    assert wanted_figures(notes, images, ocr_pages=(2,)) == [SHOT, FLOW]
    assert wanted_figures(notes, images, ocr_pages=(1, 2, 3)) == []


def test_next_stage_depends_on_figure_blocks() -> None:
    assert next_stage_after([Block(BlockKind.PARAGRAPH, "正文")]) == (
        DocumentStage.CHUNK,
        task_names.CHUNK_DOCUMENT,
    )
    assert next_stage_after([_figure(SHOT)]) == (DocumentStage.FIGURE, task_names.DESCRIBE_FIGURES)


def test_describing_documents_leave_not_described_to_the_figure_stage() -> None:
    notes = (FigureNote(0, None, SHOT, None), FigureNote(0, None, None, FigureSkip.PLACEHOLDER))
    parsed = ParsedDocument((Block(BlockKind.PARAGRAPH, "正文"),), None, figures=notes)
    assert with_figure_warnings(parsed).warnings == (
        "figures_not_described:1",
        "figures_unreadable:1",
    )
    assert with_figure_warnings(parsed, describing=True).warnings == ("figures_unreadable:1",)
