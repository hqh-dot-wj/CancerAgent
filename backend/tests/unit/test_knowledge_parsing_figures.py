"""图片计数与取图：单张图的判断、data URI、登记与重复图、报告和告警（F1），
解析限制里的图片上限、留下原始字节、插 FIGURE 块（F3）。见 knowledge-figures-v1.md。
"""

from __future__ import annotations

import base64
import io
import urllib.parse
from typing import Any

import pytest
from PIL import Image, ImageDraw

from app.core.config import Settings
from app.knowledge.ingest.parsing import Block, BlockKind, ParseLimits, figures
from app.knowledge.ingest.parsing.figures import (
    FigureCollector,
    classify_image,
    classify_size,
    data_uri_bytes,
    figure_report,
    figure_warnings,
    image_source,
    insert_figure_blocks,
)
from app.knowledge.ingest.parsing.ir import FigureNote, FigureSkip
from tests.helpers.knowledge_parsing_samples import data_uri, digest

pytestmark = pytest.mark.unit

DEFAULT_LIMITS = ParseLimits()


def png(width: int = 300, height: int = 200, *, drawn: bool = True, mode: str = "RGB") -> bytes:
    background = (0, 0, 0, 0) if mode == "RGBA" else "white"
    image = Image.new(mode, (width, height), background)
    if drawn:
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, width // 2, height // 2), outline="black", width=3)
        draw.line((0, height - 1, width - 1, 0), fill="black", width=2)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def svg(width: str | None, height: str | None) -> bytes:
    size = "".join(
        f" {name}='{value}'" for name, value in (("width", width), ("height", height)) if value
    )
    return f"<?xml version='1.0'?><svg xmlns='http://www.w3.org/2000/svg'{size}></svg>".encode()


def test_content_image_needs_description() -> None:
    assert classify_image(png()) is None


@pytest.mark.parametrize("options", [{}, {"no_jp2": True}])
def test_jpeg2000_is_a_raster_format(options: dict[str, bool]) -> None:
    # PDF 里 JPXDecode 的图取出来是 JPEG 2000：JP2 容器或裸码流
    image = Image.open(io.BytesIO(png()))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG2000", **options)
    assert classify_image(buffer.getvalue()) is None


def test_transparent_line_drawing_is_not_blank() -> None:
    # 透明底上的黑线：不铺白底的话，透明像素和线条同为黑色，会被误判成纯色
    assert classify_image(png(mode="RGBA")) is None


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (png(300, 200, drawn=False), FigureSkip.BLANK),
        (png(40, 40), FigureSkip.SMALL),
        (png(1000, 60), FigureSkip.THIN),
        (png(1, 1), FigureSkip.SMALL),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, FigureSkip.BROKEN),
        (b"\x01\x00\x00\x00 EMF payload", FigureSkip.UNSUPPORTED),
        (svg("800", "600"), FigureSkip.UNSUPPORTED),
        (svg(None, None), FigureSkip.UNSUPPORTED),
        (svg("24px", "24px"), FigureSkip.SMALL),
    ],
)
def test_decorative_and_unreadable_images(data: bytes, expected: FigureSkip) -> None:
    assert classify_image(data) is expected


@pytest.mark.parametrize("data", [png(1, 1), svg("1px", "1px")])
def test_tiny_image_on_web_page_is_lazy_load_placeholder(data: bytes) -> None:
    assert classify_image(data, web=True) is FigureSkip.PLACEHOLDER


def test_size_limits_are_checked_before_decoding() -> None:
    data = png()
    assert classify_image(data, max_pixels=300 * 200 - 1) is FigureSkip.TOO_LARGE
    assert classify_image(data, max_pixels=300 * 200) is None
    assert classify_image(data, max_bytes=len(data) - 1) is FigureSkip.TOO_LARGE
    assert classify_image(data, max_bytes=len(data)) is None
    assert classify_image(svg("800", "600"), max_pixels=800 * 600 - 1) is FigureSkip.TOO_LARGE
    assert classify_size(800, 600, max_pixels=800 * 600 - 1) is FigureSkip.TOO_LARGE


def test_classify_size_order() -> None:
    assert classify_size(2, 2, web=True) is FigureSkip.PLACEHOLDER
    assert classify_size(2, 2) is FigureSkip.SMALL
    assert classify_size(47, 400) is FigureSkip.SMALL
    assert classify_size(1300, 100) is FigureSkip.THIN
    assert classify_size(800, 600) is None


def test_data_uri_bytes() -> None:
    data = png()
    encoded = base64.b64encode(data).decode()
    assert data_uri_bytes(f"data:image/png;base64,{encoded}") == data
    wrapped = "\n".join(encoded[i : i + 76] for i in range(0, len(encoded), 76))
    assert data_uri_bytes(f" data:image/png;base64,{wrapped} ") == data
    raw = svg("1px", "1px")
    assert data_uri_bytes("data:image/svg+xml," + urllib.parse.quote(raw)) == raw
    assert data_uri_bytes("data:image/png;base64,@@@") is FigureSkip.BROKEN
    assert data_uri_bytes("data:image/png;base64") is FigureSkip.BROKEN


def test_data_uri_over_limit_is_not_decoded() -> None:
    assert data_uri_bytes("data:image/png;base64," + "A" * 40, max_bytes=10) is FigureSkip.TOO_LARGE
    assert data_uri_bytes("data:image/png;base64," + "A" * 40, max_bytes=30) == bytes(30)


def test_image_source_prefers_lazy_load_attributes() -> None:
    placeholder = "data:image/svg+xml,%3Csvg%3E"
    real = "https://mmbiz.example/real.png"
    assert image_source({"src": placeholder, "data-src": real}) == real
    assert image_source({"src": "a.png", "data-src": "  "}) == "a.png"
    assert image_source({}) == ""


def test_collector_sources() -> None:
    collector = FigureCollector(DEFAULT_LIMITS, web=True)
    encoded = base64.b64encode(png()).decode()
    collector.add_source(f"data:image/png;base64,{encoded}", position=0)
    collector.add_source("https://example.com/a.png", position=1)
    collector.add_source("./images/b.png", position=1)
    collector.add_source("data:image/png;base64,@@", position=2)
    collector.add_source("   ", position=2)
    skips = [note.skip for note in collector.finish()]
    assert skips == [None, FigureSkip.LINKED, FigureSkip.LINKED, FigureSkip.BROKEN]


def test_same_image_is_decoded_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bytes] = []

    def counting(data: bytes, **options: Any) -> FigureSkip | None:
        calls.append(data)
        return None

    monkeypatch.setattr(figures, "classify_image", counting)
    collector = FigureCollector(DEFAULT_LIMITS)
    for position in range(5):
        collector.add_image(b"same", position=position, page=1)
    collector.add_image(b"other", position=5, page=1)
    assert calls == [b"same", b"other"]


@pytest.mark.parametrize(
    ("pages", "repeated"),
    [
        ((1, 2, 3), True),
        ((1, 2), False),
        ((4, 4, 4), False),  # 同一页算一处
        ((None, None, None), True),  # 没有页的格式按出现次数算
    ],
)
def test_image_in_three_places_is_repeated(pages: tuple[int | None, ...], repeated: bool) -> None:
    collector = FigureCollector(DEFAULT_LIMITS)
    data = png()
    for position, page in enumerate(pages):
        collector.add_image(data, position=position, page=page)
    collector.add_image(png(400, 300), position=9, page=9)
    notes = collector.finish()
    expected = FigureSkip.REPEATED if repeated else None
    assert [note.skip for note in notes[:-1]] == [expected] * len(pages)
    assert notes[-1].skip is None


def test_repeated_only_applies_to_content_images() -> None:
    collector = FigureCollector(DEFAULT_LIMITS)
    for page in (1, 2, 3):
        collector.add_image(png(10, 10), position=page, page=page)
    assert {note.skip for note in collector.finish()} == {FigureSkip.SMALL}


def test_collector_stops_inspecting_after_limit() -> None:
    collector = FigureCollector(ParseLimits(figure_max_inspected=1))
    collector.add_image(png(), position=0)
    assert collector.saturated
    collector.add_image(png(400, 300), position=1)
    collector.add_image(png(), position=2)  # 已经检查过的图照常沿用结论
    assert [note.skip for note in collector.finish()] == [None, FigureSkip.OVER_LIMIT, None]


def test_collector_judges_with_its_limits() -> None:
    data = png()
    by_pixels = FigureCollector(ParseLimits(figure_max_pixels=300 * 200 - 1))
    by_pixels.add_image(data, position=0)
    by_bytes = FigureCollector(ParseLimits(figure_max_bytes=len(data) - 1), web=True)
    by_bytes.add_image(data, position=0)
    by_bytes.add_source(data_uri(data), position=1)  # data URI 按长度估算，超限的不解码
    assert by_pixels.limits.figure_max_pixels == 300 * 200 - 1
    assert [note.skip for note in by_pixels.finish()] == [FigureSkip.TOO_LARGE]
    assert [note.skip for note in by_bytes.finish()] == [FigureSkip.TOO_LARGE] * 2


def test_parse_limits_figure_defaults_match_settings(test_settings: Settings) -> None:
    limits = ParseLimits()
    assert (limits.figure_max_bytes, limits.figure_max_pixels) == (
        figures.MAX_FIGURE_BYTES,
        figures.MAX_FIGURE_PIXELS,
    )
    assert (limits.figure_max_inspected, limits.figure_keep) == (500, 0)
    assert ParseLimits.from_settings(test_settings) == limits


def test_parse_limits_from_settings_reads_figure_limits(test_settings: Settings) -> None:
    settings = test_settings.model_copy(
        update={
            "knowledge_parse_max_pages": 9,
            "knowledge_figure_max_bytes": 1024 * 1024,
            "knowledge_figure_max_pixels": 2_000_000,
            "knowledge_figure_max_extract": 7,
        }
    )
    assert ParseLimits.from_settings(settings, figure_keep=3) == ParseLimits(
        max_pages=9,
        max_chars=settings.knowledge_parse_max_chars,
        max_unzipped_bytes=settings.knowledge_parse_max_unzipped_bytes,
        figure_max_bytes=1024 * 1024,
        figure_max_pixels=2_000_000,
        figure_max_inspected=7,
        figure_keep=3,
    )
    assert ParseLimits.from_settings(settings).figure_keep == 0


def test_collector_keeps_nothing_by_default() -> None:
    collector = FigureCollector(DEFAULT_LIMITS)
    collector.add_image(png(), position=0)
    assert [note.skip for note in collector.finish()] == [None]
    assert collector.kept_images() == {}


def test_collector_keeps_distinct_content_images_in_order() -> None:
    first, second, third = png(), png(400, 300), png(500, 300)
    collector = FigureCollector(ParseLimits(figure_keep=2))
    collector.add_image(png(10, 10), position=0)  # 小图标不留
    collector.add_image(second, position=0)
    collector.add_image(first, position=1)
    collector.add_image(second, position=2)  # 同一张图只留一份
    collector.add_image(third, position=3)  # 超过 figure_keep：照常登记、仍算有内容，只是不留字节
    notes = collector.finish()
    assert [note.skip for note in notes] == [FigureSkip.SMALL, None, None, None, None]
    kept = collector.kept_images()
    assert kept == {digest(second): second, digest(first): first}
    assert list(kept) == [digest(second), digest(first)]  # 按文档顺序


def test_repeated_images_are_not_kept_and_take_no_slot() -> None:
    logo, chart = png(), png(400, 300)
    collector = FigureCollector(ParseLimits(figure_keep=1))
    for page in (1, 2, 3):
        collector.add_image(logo, position=page, page=page)
    collector.add_image(chart, position=4, page=3)
    notes = collector.finish()
    assert [note.skip for note in notes] == [FigureSkip.REPEATED] * 3 + [None]
    assert collector.kept_images() == {digest(chart): chart}


def test_over_limit_images_are_not_kept() -> None:
    first, second = png(), png(400, 300)
    collector = FigureCollector(ParseLimits(figure_max_inspected=1, figure_keep=5))
    collector.add_image(first, position=0)
    collector.add_image(second, position=1)
    assert [note.skip for note in collector.finish()] == [None, FigureSkip.OVER_LIMIT]
    assert collector.kept_images() == {digest(first): first}


def test_kept_bytes_stop_at_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    first, large, small = png(), png(400, 300), png(100, 100)
    assert len(large) > len(small)
    monkeypatch.setattr(figures, "MAX_KEPT_BYTES", len(first) + len(small))
    collector = FigureCollector(ParseLimits(figure_keep=5))
    collector.add_image(first, position=0)
    collector.add_image(large, position=1)  # 放不下
    collector.add_image(small, position=2)  # 放得下也不再留：按文档顺序，前面断了后面就不留
    assert [note.skip for note in collector.finish()] == [None, None, None]
    assert collector.kept_images() == {digest(first): first}


def _figure(sha: str, page: int | None = None) -> Block:
    return Block(BlockKind.FIGURE, "", page=page, figure=sha)


def test_insert_figure_blocks_at_their_positions() -> None:
    blocks = (
        Block(BlockKind.HEADING, "一", level=1, page=1),
        Block(BlockKind.PARAGRAPH, "二", page=1),
        Block(BlockKind.PARAGRAPH, "三", page=2),
    )
    notes = [
        FigureNote(0, 1, "a", None),
        FigureNote(2, 1, "b", None),
        FigureNote(2, 1, "a", None),  # 同一张图出现两处：插两个块
        FigureNote(2, 1, "c", FigureSkip.SMALL),  # 过滤掉的不插，哪怕摘要在 digests 里
        FigureNote(2, 1, "c", FigureSkip.REPEATED),
        FigureNote(2, 1, None, FigureSkip.LINKED),
        FigureNote(3, 2, "d", None),  # 没留下字节（不在 digests 里）的不插
        FigureNote(3, 2, "b", None),  # position 等于块数：接在最后
    ]
    result = insert_figure_blocks(blocks, iter(notes), {"a", "b", "c"})
    assert result == (
        _figure("a", 1),
        blocks[0],
        blocks[1],
        _figure("b", 1),
        _figure("a", 1),
        blocks[2],
        _figure("b", 2),
    )


def test_insert_figure_blocks_edge_cases() -> None:
    paragraph = Block(BlockKind.PARAGRAPH, "正文")
    assert insert_figure_blocks((paragraph,), [], {"a"}) == (paragraph,)
    assert insert_figure_blocks((paragraph,), [FigureNote(0, None, "a", None)], set()) == (
        paragraph,
    )
    assert insert_figure_blocks((), [FigureNote(0, None, "a", None)], {"a"}) == (_figure("a"),)
    tail = [FigureNote(1, None, "b", None), FigureNote(1, None, "a", None)]
    assert insert_figure_blocks([paragraph], tail, ["a", "b"]) == (
        paragraph,
        _figure("b"),
        _figure("a"),
    )


def test_report_and_warnings() -> None:
    notes = [
        FigureNote(0, None, "a", None),
        FigureNote(1, None, "b", None),
        FigureNote(2, None, None, FigureSkip.SMALL),
        FigureNote(3, None, "c", FigureSkip.REPEATED),
        FigureNote(4, None, None, FigureSkip.PLACEHOLDER),
        FigureNote(5, None, None, FigureSkip.LINKED),
        FigureNote(5, None, None, FigureSkip.LINKED),
    ]
    assert figure_report(notes) == {
        "found": 7,
        "content": 2,
        "filtered": {"small": 1, "repeated": 1},
        "unreadable": {"placeholder": 1, "linked": 2},
    }
    assert figure_warnings(notes) == ("figures_not_described:2", "figures_unreadable:3")
    assert figure_report([]) == {"found": 0, "content": 0, "filtered": {}, "unreadable": {}}
    assert figure_warnings([FigureNote(0, None, None, FigureSkip.THIN)]) == ()
