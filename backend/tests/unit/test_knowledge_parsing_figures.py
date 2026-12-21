"""F1 图片计数：单张图的判断、data URI、登记与重复图、报告和告警（knowledge-figures-v1.md）。"""

from __future__ import annotations

import base64
import io
import urllib.parse

import pytest
from PIL import Image, ImageDraw

from app.knowledge.ingest.parsing import figures
from app.knowledge.ingest.parsing.figures import (
    FigureCollector,
    classify_image,
    classify_size,
    data_uri_bytes,
    figure_report,
    figure_warnings,
    image_source,
)
from app.knowledge.ingest.parsing.ir import FigureNote, FigureSkip

pytestmark = pytest.mark.unit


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


def test_size_limits_are_checked_before_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    data = png()
    monkeypatch.setattr(figures, "MAX_FIGURE_PIXELS", 300 * 200 - 1)
    assert classify_image(data) is FigureSkip.TOO_LARGE
    monkeypatch.setattr(figures, "MAX_FIGURE_BYTES", len(data) - 1)
    assert classify_image(data) is FigureSkip.TOO_LARGE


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


def test_data_uri_over_limit_is_not_decoded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(figures, "MAX_FIGURE_BYTES", 10)
    assert data_uri_bytes("data:image/png;base64," + "A" * 40) is FigureSkip.TOO_LARGE


def test_image_source_prefers_lazy_load_attributes() -> None:
    placeholder = "data:image/svg+xml,%3Csvg%3E"
    real = "https://mmbiz.example/real.png"
    assert image_source({"src": placeholder, "data-src": real}) == real
    assert image_source({"src": "a.png", "data-src": "  "}) == "a.png"
    assert image_source({}) == ""


def test_collector_sources() -> None:
    collector = FigureCollector(web=True)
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

    def counting(data: bytes, *, web: bool = False) -> FigureSkip | None:
        calls.append(data)
        return None

    monkeypatch.setattr(figures, "classify_image", counting)
    collector = FigureCollector()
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
    collector = FigureCollector()
    data = png()
    for position, page in enumerate(pages):
        collector.add_image(data, position=position, page=page)
    collector.add_image(png(400, 300), position=9, page=9)
    notes = collector.finish()
    expected = FigureSkip.REPEATED if repeated else None
    assert [note.skip for note in notes[:-1]] == [expected] * len(pages)
    assert notes[-1].skip is None


def test_repeated_only_applies_to_content_images() -> None:
    collector = FigureCollector()
    for page in (1, 2, 3):
        collector.add_image(png(10, 10), position=page, page=page)
    assert {note.skip for note in collector.finish()} == {FigureSkip.SMALL}


def test_collector_stops_inspecting_after_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(figures, "MAX_INSPECTED", 1)
    collector = FigureCollector()
    collector.add_image(png(), position=0)
    assert collector.saturated
    collector.add_image(png(400, 300), position=1)
    collector.add_image(png(), position=2)  # 已经检查过的图照常沿用结论
    assert [note.skip for note in collector.finish()] == [None, FigureSkip.OVER_LIMIT, None]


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
