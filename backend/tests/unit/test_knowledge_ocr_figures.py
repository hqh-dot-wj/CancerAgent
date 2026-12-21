"""OCR 页上的图片区域（knowledge-figures-v1.md 第 3.1 节 F4）：作业结果里的区域记录、按比例裁图、
和本地图同一套过滤、摘要稳定，以及图片统计与告警的合并、重算。"""

from __future__ import annotations

import io
import json

import pytest
from PIL import Image

from app.knowledge.ingest.figures.crops import (
    BASE_SCALE,
    MAX_CROP_SIDE,
    MIN_DETAIL_SIDE,
    RENDER_SCALE,
    FigureRegion,
    collect_crops,
    crop_png,
    load_regions,
    output_side,
    pixel_box,
    whole_image,
)
from app.knowledge.ingest.ocr_merge import (
    REGIONS_KEY,
    JobOutput,
    dump_job_output,
    job_blocks,
    job_output,
    load_job_output,
)
from app.knowledge.ingest.parsing import Block, BlockKind, ParsedDocument, ParseLimits, dump_blocks
from app.knowledge.ingest.parsing.figures import (
    add_figure_stats,
    figure_report,
    refresh_figure_warnings,
)
from app.knowledge.ingest.parsing.ir import FigureNote, FigureSkip
from app.model_hub.domain import LayoutKind, ParsedLayoutBlock
from tests.helpers.knowledge_parsing_samples import PdfPicture, digest, figure_image, pdf_bytes

pytestmark = pytest.mark.unit

H, P = BlockKind.HEADING, BlockKind.PARAGRAPH
PAGE_W, PAGE_H = 612, 792  # pdf_bytes 的页面（磅）
# pdf_bytes 把每页第一张图画在 x 72–272、离页面底边 100–250 磅处，换成左上角原点的比例
PICTURE_BOX = (72 / PAGE_W, (PAGE_H - 250) / PAGE_H, 272 / PAGE_W, (PAGE_H - 100) / PAGE_H)
PICTURE_PT = (200, 150)  # 画出来的大小（磅）
BLANK_BOX = (0.6, 0.05, 0.95, 0.3)  # 页面右上角的空白
SMALL_BOX = (0.5, 0.5, 0.52, 0.52)
THIN_BOX = (0.0, 0.05, 1.0, 0.085)
KEEP = ParseLimits(figure_keep=50)
PICTURE = PdfPicture(figure_image(color="crimson", fmt="JPEG"), 300, 200)
OTHER_PICTURE = PdfPicture(figure_image(color="seagreen", fmt="JPEG"), 300, 200)


def layout(
    page: int, kind: LayoutKind, text: str = "", region: tuple[float, ...] | None = None
) -> ParsedLayoutBlock:
    box = None if region is None else (region[0], region[1], region[2], region[3])
    return ParsedLayoutBlock(page, kind, text, region=box)


# ---------------------------------------------------------------- 作业结果里的区域


def test_job_output_records_image_regions_between_blocks() -> None:
    items = [
        layout(0, LayoutKind.TITLE, "第一章"),
        layout(0, LayoutKind.IMAGE, region=PICTURE_BOX),
        layout(0, LayoutKind.CAPTION, "图 1"),
        layout(1, LayoutKind.HEADER, "页眉"),
        layout(1, LayoutKind.IMAGE),  # 上游没给区域
        layout(1, LayoutKind.TEXT, "正文"),
        layout(9, LayoutKind.IMAGE, region=BLANK_BOX),  # 越界的页就近归到末页
    ]
    output = job_output((3, 7), items)
    assert output.blocks == (
        Block(H, "第一章", 1, 3),
        Block(BlockKind.CAPTION, "图 1", 0, 3),
        Block(P, "正文", 0, 7),
    )
    assert output.regions == (
        FigureRegion(1, 3, PICTURE_BOX),
        FigureRegion(2, 7, None),
        FigureRegion(3, 7, BLANK_BOX),
    )
    assert job_blocks((3, 7), items) == output.blocks
    assert job_output((), items) == JobOutput(())


def test_job_output_round_trips_through_ocr_json() -> None:
    output = JobOutput(
        (Block(P, "正文", page=2),),
        (FigureRegion(0, 2, PICTURE_BOX), FigureRegion(1, 2, None)),
    )
    raw = dump_job_output(output, (2,), {"model": "paddle-vl-parser", "cost_cny": 0.1})
    assert load_job_output(raw) == output
    payload = json.loads(raw)
    assert payload["report"]["model"] == "paddle-vl-parser"
    assert payload["report"][REGIONS_KEY][1] == {"i": 1, "p": 2}
    # 没有图片区域时不多写这一项，格式和以前一样
    plain = dump_job_output(JobOutput(output.blocks), (2,), {"model": "m"})
    assert REGIONS_KEY not in json.loads(plain)["report"]


def test_results_written_before_f4_have_no_regions() -> None:
    old = dump_blocks(ParsedDocument((Block(P, "正文", page=1),), 1, (1,)), {"model": "m"})
    assert load_job_output(old) == JobOutput((Block(P, "正文", page=1),))


@pytest.mark.parametrize("raw", [{"i": 0}, [{"i": 0, "p": 1, "r": [0.1, 0.2]}], ["坏的"], [{}]])
def test_malformed_regions_are_rejected(raw: object) -> None:
    with pytest.raises(ValueError, match="图片区域"):
        load_regions(raw)


# ---------------------------------------------------------------- 按比例裁图


def test_pixel_box_rounds_outwards_and_clamps() -> None:
    assert pixel_box((100, 200), (0.105, 0.25, 0.5, 0.751)) == (10, 50, 50, 151)
    assert pixel_box((100, 200), (0.0, 0.0, 1.0, 1.0)) == (0, 0, 100, 200)
    assert pixel_box((100, 200), (0.5, 0.5, 0.5, 0.9)) is None


def test_crop_png_shrinks_large_regions() -> None:
    page = Image.new("RGB", (MAX_CROP_SIDE * 2, MAX_CROP_SIDE), "white")
    data = crop_png(page, (0.0, 0.0, 1.0, 1.0))
    assert isinstance(data, bytes)
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "PNG"
        assert image.size == (MAX_CROP_SIDE, MAX_CROP_SIDE // 2)


@pytest.mark.parametrize(
    ("rendered", "expected"),
    [
        (576, 576),  # 研报侧栏的小图（144 磅宽）：用上 4 倍的全部像素
        (1600, MIN_DETAIL_SIDE),  # 中等的图：放到下限为止
        (3000, 1500),  # 大图：和以前按 2 倍渲染的尺寸一样
        (4096, MAX_CROP_SIDE),
    ],
)
def test_output_side_gives_small_charts_more_detail(rendered: int, expected: int) -> None:
    assert output_side(rendered) == expected


def test_crop_png_judges_small_and_thin_at_the_base_scale() -> None:
    side = 4096  # 2 的幂：比例换算没有误差
    page = Image.new("RGB", (side, side), "white")
    # 4 倍下 80×80 像素，按 2 倍是 40×40：仍算小图，不因为渲染倍率提高就送去识别
    assert crop_png(page, (0.0, 0.0, 80 / side, 80 / side)) is FigureSkip.SMALL
    assert crop_png(page, (0.0, 0.0, 1.0, 120 / side)) is FigureSkip.THIN
    assert crop_png(page, (0.5, 0.5, 0.5, 0.9)) is FigureSkip.SMALL  # 裁不出像素


def _opened(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def test_picture_region_is_cropped_at_the_fixed_scale() -> None:
    data = pdf_bytes(["alpha"], pictures={0: [PICTURE]})
    notes, kept = collect_crops(data, [FigureRegion(4, 1, PICTURE_BOX)], KEEP)
    [note] = notes
    assert (note.position, note.page, note.skip) == (4, 1, None)
    assert note.digest is not None
    assert list(kept) == [note.digest]
    assert digest(kept[note.digest]) == note.digest  # 摘要是裁出来的 PNG 字节的 sha256
    image = _opened(kept[note.digest])
    width, height = image.size
    expected = tuple(side * RENDER_SCALE for side in PICTURE_PT)
    assert width == pytest.approx(expected[0], abs=2)
    assert height == pytest.approx(expected[1], abs=2)
    assert width / height == pytest.approx(PICTURE_PT[0] / PICTURE_PT[1], rel=0.01)
    red, green, _ = image.convert("RGB").getpixel((width * 3 // 10, height // 2))
    assert (red > 150, green < 100) == (True, True)  # 落在图里的红色块上：裁的位置对


def test_whole_page_region_keeps_the_base_size() -> None:
    data = pdf_bytes(["alpha"], pictures={0: [PICTURE]})
    notes, kept = collect_crops(data, [FigureRegion(0, 1, (0.0, 0.0, 1.0, 1.0))], KEEP)
    [note] = notes
    assert note.skip is None and note.digest is not None
    image = _opened(kept[note.digest])
    assert image.size[1] == pytest.approx(PAGE_H * BASE_SCALE, abs=2)
    assert image.size[0] == pytest.approx(PAGE_W * BASE_SCALE, abs=2)


def test_same_file_gives_same_digest() -> None:
    data = pdf_bytes(["alpha"], pictures={0: [PICTURE]})
    first, _ = collect_crops(data, [FigureRegion(0, 1, PICTURE_BOX)], KEEP)
    again, _ = collect_crops(data, [FigureRegion(0, 1, PICTURE_BOX)], KEEP)
    assert [note.digest for note in first] == [note.digest for note in again]


def test_crops_use_the_local_filters() -> None:
    data = pdf_bytes(["alpha"], pictures={0: [PICTURE]})
    regions = [
        FigureRegion(0, 1, BLANK_BOX),
        FigureRegion(1, 1, SMALL_BOX),
        FigureRegion(2, 1, THIN_BOX),
        FigureRegion(3, 1, None),
        FigureRegion(4, 1, PICTURE_BOX),
    ]
    notes, kept = collect_crops(data, regions, KEEP)
    skips = {note.position: note.skip for note in notes}
    assert skips == {
        0: FigureSkip.BLANK,
        1: FigureSkip.SMALL,
        2: FigureSkip.THIN,
        3: FigureSkip.BROKEN,
        4: None,
    }
    assert len(kept) == 1


def test_keep_budget_limits_stored_crops_but_not_counts() -> None:
    data = pdf_bytes(["alpha", "omega"], pictures={0: [PICTURE], 1: [OTHER_PICTURE]})
    regions = [FigureRegion(0, 2, PICTURE_BOX), FigureRegion(0, 1, PICTURE_BOX)]
    notes, kept = collect_crops(data, regions, ParseLimits(figure_keep=1))
    assert [(note.page, note.skip) for note in notes] == [(1, None), (2, None)]
    assert list(kept) == [notes[0].digest]  # 按页序留：第 1 页的先占名额
    _, none_kept = collect_crops(data, regions, ParseLimits(figure_keep=0))
    assert none_kept == {}


def test_inspection_limit_stops_rendering() -> None:
    data = pdf_bytes(["alpha", "omega"], pictures={0: [PICTURE], 1: [OTHER_PICTURE]})
    regions = [FigureRegion(0, 1, PICTURE_BOX), FigureRegion(0, 2, PICTURE_BOX)]
    notes, _ = collect_crops(data, regions, ParseLimits(figure_keep=5, figure_max_inspected=1))
    assert [note.skip for note in notes] == [None, FigureSkip.OVER_LIMIT]


def test_unrenderable_file_marks_regions_broken() -> None:
    notes, kept = collect_crops(b"%PDF-1.4 broken", [FigureRegion(0, 1, PICTURE_BOX)], KEEP)
    assert [note.skip for note in notes] == [FigureSkip.BROKEN]
    assert kept == {}
    # 页码越界（原文件和作业的页映射对不上）也一样
    data = pdf_bytes(["alpha"])
    notes, _ = collect_crops(data, [FigureRegion(0, 3, PICTURE_BOX)], KEEP)
    assert [note.skip for note in notes] == [FigureSkip.BROKEN]


def test_whole_image_is_one_figure_at_the_start_of_page_one() -> None:
    picture = figure_image()
    notes, kept = whole_image(picture, KEEP)
    assert notes == (FigureNote(0, 1, digest(picture), None),)
    assert kept == {digest(picture): picture}
    tiny = figure_image(20, 20)
    notes, kept = whole_image(tiny, KEEP)
    assert [note.skip for note in notes] == [FigureSkip.SMALL]
    assert kept == {}


# ---------------------------------------------------------------- 统计与告警


def _note(skip: FigureSkip | None, page: int = 2) -> FigureNote:
    return FigureNote(0, page, None if skip else "d" * 64, skip)


def test_stats_add_ocr_regions_to_local_counts() -> None:
    local = figure_report([_note(None, 1), _note(FigureSkip.SMALL, 1), _note(FigureSkip.LINKED, 1)])
    ocr = [_note(None), _note(FigureSkip.SMALL), _note(FigureSkip.BLANK), _note(FigureSkip.BROKEN)]
    assert add_figure_stats(local, ocr) == {
        "found": 7,
        "content": 2,
        "filtered": {"small": 2, "blank": 1},
        "unreadable": {"linked": 1, "broken": 1},
    }
    assert add_figure_stats(None, ocr) == figure_report(ocr)
    assert add_figure_stats(local, ()) == local


def test_figure_warnings_are_recomputed_from_stats() -> None:
    stats = {"found": 4, "content": 3, "filtered": {}, "unreadable": {"broken": 1}}
    old = ("ocr_skipped_pages:2", "figures_not_described:1", "figures_unreadable:5")
    assert refresh_figure_warnings(old, stats, describing=False) == (
        "ocr_skipped_pages:2",
        "figures_not_described:3",
        "figures_unreadable:1",
    )
    # 有图交给 figure 阶段时「未识别」由它按结果算
    assert refresh_figure_warnings(old, stats, describing=True) == (
        "ocr_skipped_pages:2",
        "figures_unreadable:1",
    )
    empty = {"found": 0, "content": 0, "filtered": {}, "unreadable": {}}
    assert refresh_figure_warnings(old, empty, describing=False) == ("ocr_skipped_pages:2",)
