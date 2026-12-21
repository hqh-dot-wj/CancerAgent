"""文档里的图片：在本地判断、计数，不调模型（docs/design/knowledge-figures-v1.md 第 3、4、8 节）。

插件每遇到一处图片就交给 FigureCollector，收尾时再按「同一张图出现在 3 处及以上」筛一遍；
结果进 parse_report.figures 和告警。图片和原文件一样不可信：先看字节数和像素数，再解码。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import re
import urllib.parse
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from PIL import Image, ImageStat, UnidentifiedImageError

from app.knowledge.ingest.parsing.ir import FigureNote, FigureSkip

__all__ = [
    "FILTERED_SKIPS",
    "NOT_DESCRIBED_WARNING",
    "UNREADABLE_WARNING",
    "FigureCollector",
    "classify_image",
    "classify_size",
    "data_uri_bytes",
    "figure_report",
    "figure_warnings",
    "image_source",
]

MAX_FIGURE_BYTES = 10 * 1024 * 1024
MAX_FIGURE_PIXELS = 40_000_000
MAX_INSPECTED = 500  # 一份文档最多解码这么多张不同的图，再多的记 over_limit
MIN_SIDE = 48
MIN_AREA = 96 * 96
MAX_ASPECT = 12
MIN_STDDEV = 4.0  # 灰度标准差低于它算纯色
PLACEHOLDER_SIDE = 2  # 长宽都不超过 2 像素：网页懒加载的占位图
REPEATED_PLACES = 3
_SAMPLE_SIZE = (64, 64)
_SNIFF_BYTES = 1024
_BASE64_RATIO = 3 / 4
_WEBP_RIFF = b"RIFF"
_WEBP_TAG = b"WEBP"
_WEBP_TAG_AT = slice(8, 12)  # RIFF 头：4 字节标识、4 字节长度，接着是格式名

NOT_DESCRIBED_WARNING = "figures_not_described"
UNREADABLE_WARNING = "figures_unreadable"

FILTERED_SKIPS = (FigureSkip.SMALL, FigureSkip.THIN, FigureSkip.BLANK, FigureSkip.REPEATED)
_UNREADABLE_SKIPS = tuple(skip for skip in FigureSkip if skip not in FILTERED_SKIPS)
_RASTER_MAGIC = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"BM",
    b"II*\x00",
    b"MM\x00*",
    b"\x00\x00\x00\x0cjP  \r\n\x87\n",  # JPEG 2000（JP2 容器），PDF 的 JPXDecode 图取出来是它
    b"\xffO\xffQ",  # JPEG 2000 裸码流
)
_DECODE_ERRORS = (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError)
_SVG_TAG = re.compile(rb"<svg\b[^>]*>", re.IGNORECASE)
_SVG_SIZE = re.compile(rb"""\b(width|height)\s*=\s*["']?\s*([\d.]+)\s*(?:px)?\s*["'\s/>]""")
_DATA_SCHEME = "data:"
_DATA_URI = re.compile(r"data:([^,]*),(.*)", re.IGNORECASE | re.DOTALL)
_WHITESPACE = re.compile(r"\s+")
_LAZY_SOURCE_ATTRS = ("data-src", "data-original", "data-lazy-src", "data-actualsrc", "src")


def classify_size(width: int, height: int, *, web: bool = False) -> FigureSkip | None:
    """只看尺寸能下的结论；None 表示尺寸上看不出是装饰图。"""
    if width * height > MAX_FIGURE_PIXELS:
        return FigureSkip.TOO_LARGE
    if web and max(width, height) <= PLACEHOLDER_SIDE:
        return FigureSkip.PLACEHOLDER
    if min(width, height) < MIN_SIDE or width * height < MIN_AREA:
        return FigureSkip.SMALL
    if max(width, height) > MAX_ASPECT * min(width, height):
        return FigureSkip.THIN
    return None


def classify_image(data: bytes, *, web: bool = False) -> FigureSkip | None:
    """一张图要不要识别；web 为 True 时（md、html）1×1 这类图按懒加载占位图算。"""
    if len(data) > MAX_FIGURE_BYTES:
        return FigureSkip.TOO_LARGE
    if _SVG_TAG.search(data[:_SNIFF_BYTES]):
        return _classify_svg(data, web=web)
    if not _is_raster(data):
        return FigureSkip.UNSUPPORTED
    try:
        with Image.open(io.BytesIO(data)) as image:
            return classify_size(*image.size, web=web) or _blank_or_none(image)
    except _DECODE_ERRORS:
        return FigureSkip.BROKEN
    except Image.DecompressionBombError:
        return FigureSkip.TOO_LARGE


def _is_raster(data: bytes) -> bool:
    is_webp = data.startswith(_WEBP_RIFF) and data[_WEBP_TAG_AT] == _WEBP_TAG
    return is_webp or data.startswith(_RASTER_MAGIC)


def _classify_svg(data: bytes, *, web: bool) -> FigureSkip:
    """SVG 不渲染：只读根标签上写明的宽高，判断是不是占位图或图标，其余按不支持记。"""
    tag = _SVG_TAG.search(data[:_SNIFF_BYTES])
    sizes = {
        name.decode(): float(value)
        for name, value in _SVG_SIZE.findall(tag.group(0) if tag else b"")
        if value.replace(b".", b"", 1).isdigit()
    }
    if len(sizes) < len(("width", "height")):
        return FigureSkip.UNSUPPORTED
    width, height = round(sizes["width"]), round(sizes["height"])
    return classify_size(width, height, web=web) or FigureSkip.UNSUPPORTED


def _blank_or_none(image: Image.Image) -> FigureSkip | None:
    """缩成小图看灰度：先铺在白底上，透明底的线条图不会被当成纯色。"""
    image.draft("RGB", _SAMPLE_SIZE)  # 只对 JPEG 有效：解码时直接缩小
    image.thumbnail(_SAMPLE_SIZE)
    sample = image.convert("RGBA")
    flat = Image.alpha_composite(Image.new("RGBA", sample.size, "white"), sample).convert("L")
    return FigureSkip.BLANK if ImageStat.Stat(flat).stddev[0] < MIN_STDDEV else None


def image_source(attrs: Mapping[str, Any]) -> str:
    """<img> 的图片地址。懒加载的页面把真图放在 data-src 这类属性里，src 只是占位图，先看它们。"""
    for name in _LAZY_SOURCE_ATTRS:
        value = attrs.get(name)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def data_uri_bytes(uri: str) -> bytes | FigureSkip:
    """data URI 解出的字节；格式不对返回 BROKEN，明显超过上限的不解码，返回 TOO_LARGE。"""
    match = _DATA_URI.fullmatch(uri.strip())
    if match is None:
        return FigureSkip.BROKEN
    meta, payload = match.groups()
    if not meta.lower().endswith(";base64"):
        return urllib.parse.unquote_to_bytes(payload)
    payload = _WHITESPACE.sub("", payload)
    if len(payload) * _BASE64_RATIO > MAX_FIGURE_BYTES:
        return FigureSkip.TOO_LARGE
    try:
        return base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        return FigureSkip.BROKEN


class FigureCollector:
    """插件逐处登记图片；同一张图只解码一次。"""

    def __init__(self, *, web: bool = False) -> None:
        self._web = web
        self._notes: list[FigureNote] = []
        self._verdicts: dict[str, FigureSkip | None] = {}

    @property
    def saturated(self) -> bool:
        """检查满 MAX_INSPECTED 张不同的图了：取图费时的格式（PDF）可以直接记 over_limit。"""
        return len(self._verdicts) >= MAX_INSPECTED

    def add_image(self, data: bytes, *, position: int, page: int | None = None) -> None:
        digest = hashlib.sha256(data).hexdigest()
        if digest not in self._verdicts:
            verdict = (
                FigureSkip.OVER_LIMIT if self.saturated else classify_image(data, web=self._web)
            )
            self._verdicts[digest] = verdict
        self._notes.append(FigureNote(position, page, digest, self._verdicts[digest]))

    def add_skipped(self, skip: FigureSkip, *, position: int, page: int | None = None) -> None:
        """不用看字节就能下结论的图：外链、尺寸太小、格式不支持。"""
        self._notes.append(FigureNote(position, page, None, skip))

    def add_source(self, source: str, *, position: int, page: int | None = None) -> None:
        """md、html 里图片的地址：data URI 解出来看，其余（远程、相对路径）记 linked。"""
        source = source.strip()
        if not source:
            return
        if source[: len(_DATA_SCHEME)].lower() != _DATA_SCHEME:
            self.add_skipped(FigureSkip.LINKED, position=position, page=page)
            return
        data = data_uri_bytes(source)
        if isinstance(data, FigureSkip):
            self.add_skipped(data, position=position, page=page)
        else:
            self.add_image(data, position=position, page=page)

    def finish(self) -> tuple[FigureNote, ...]:
        return _mark_repeated(self._notes)


def _mark_repeated(notes: Sequence[FigureNote]) -> tuple[FigureNote, ...]:
    """同一张有内容的图出现在 3 处及以上（有页码的按页算，同一页算一处）就按重复图过滤。"""
    places: defaultdict[str, set[int]] = defaultdict(set)
    for index, note in enumerate(notes):
        if note.skip is None and note.digest is not None:
            places[note.digest].add(note.page if note.page is not None else -1 - index)
    repeated = {digest for digest, seen in places.items() if len(seen) >= REPEATED_PLACES}
    return tuple(
        replace(note, skip=FigureSkip.REPEATED)
        if note.skip is None and note.digest in repeated
        else note
        for note in notes
    )


def figure_report(notes: Iterable[FigureNote]) -> dict[str, Any]:
    """parse_report.figures：found = content + filtered 之和 + unreadable 之和。"""
    counts = Counter(note.skip for note in notes)
    return {
        "found": sum(counts.values()),
        "content": counts[None],
        "filtered": {skip.value: counts[skip] for skip in FILTERED_SKIPS if counts[skip]},
        "unreadable": {skip.value: counts[skip] for skip in _UNREADABLE_SKIPS if counts[skip]},
    }


def figure_warnings(notes: Iterable[FigureNote]) -> tuple[str, ...]:
    """有内容但没识别的图、没取到的图，各给一条告警，数字是出现的处数。"""
    report = figure_report(notes)
    unreadable = sum(report["unreadable"].values())
    warnings: list[str] = []
    if report["content"]:
        warnings.append(f"{NOT_DESCRIBED_WARNING}:{report['content']}")
    if unreadable:
        warnings.append(f"{UNREADABLE_WARNING}:{unreadable}")
    return tuple(warnings)
