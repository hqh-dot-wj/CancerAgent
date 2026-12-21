"""文档里的图片：在本地判断、计数，不调模型（docs/design/knowledge-figures-v1.md 第 3、4、8 节）。

插件每遇到一处图片就交给 FigureCollector，收尾时再按「同一张图出现在 3 处及以上」筛一遍；
结果进 parse_report.figures 和告警。图片和原文件一样不可信：先看字节数和像素数，再解码。
ParseLimits.figure_keep > 0 时还留下要识别的图片的原始字节（ParsedDocument.figure_images），
解析阶段再用 insert_figure_blocks 在图片原来的位置插 FIGURE 块。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import re
import urllib.parse
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from itertools import islice
from typing import Any

from PIL import Image, ImageStat, UnidentifiedImageError

from app.knowledge.ingest.parsing.ir import Block, BlockKind, FigureNote, FigureSkip
from app.knowledge.ingest.parsing.limits import (
    DEFAULT_FIGURE_MAX_BYTES,
    DEFAULT_FIGURE_MAX_PIXELS,
    ParseLimits,
)

__all__ = [
    "FILTERED_SKIPS",
    "NOT_DESCRIBED_WARNING",
    "UNREADABLE_WARNING",
    "FigureCollector",
    "add_figure_stats",
    "classify_image",
    "classify_size",
    "data_uri_bytes",
    "figure_report",
    "figure_warnings",
    "image_source",
    "insert_figure_blocks",
    "refresh_figure_warnings",
    "stats_warnings",
]

# 单独调用判断函数时的默认上限；插件经 FigureCollector 按 ParseLimits 里的配置判断
MAX_FIGURE_BYTES = DEFAULT_FIGURE_MAX_BYTES
MAX_FIGURE_PIXELS = DEFAULT_FIGURE_MAX_PIXELS
MAX_KEPT_BYTES = 256 * 1024 * 1024  # 一份文档留下的图片原始字节总数上限，超出就不再留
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
_NOT_DESCRIBED_PREFIX = f"{NOT_DESCRIBED_WARNING}:"
_OWN_WARNING_PREFIXES = (_NOT_DESCRIBED_PREFIX, f"{UNREADABLE_WARNING}:")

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


def classify_size(
    width: int, height: int, *, web: bool = False, max_pixels: int = MAX_FIGURE_PIXELS
) -> FigureSkip | None:
    """只看尺寸能下的结论；None 表示尺寸上看不出是装饰图。"""
    if width * height > max_pixels:
        return FigureSkip.TOO_LARGE
    if web and max(width, height) <= PLACEHOLDER_SIDE:
        return FigureSkip.PLACEHOLDER
    if min(width, height) < MIN_SIDE or width * height < MIN_AREA:
        return FigureSkip.SMALL
    if max(width, height) > MAX_ASPECT * min(width, height):
        return FigureSkip.THIN
    return None


def classify_image(
    data: bytes,
    *,
    web: bool = False,
    max_bytes: int = MAX_FIGURE_BYTES,
    max_pixels: int = MAX_FIGURE_PIXELS,
) -> FigureSkip | None:
    """一张图要不要识别；web 为 True 时（md、html）1×1 这类图按懒加载占位图算。"""
    if len(data) > max_bytes:
        return FigureSkip.TOO_LARGE
    if _SVG_TAG.search(data[:_SNIFF_BYTES]):
        return _classify_svg(data, web=web, max_pixels=max_pixels)
    if not _is_raster(data):
        return FigureSkip.UNSUPPORTED
    try:
        with Image.open(io.BytesIO(data)) as image:
            verdict = classify_size(*image.size, web=web, max_pixels=max_pixels)
            return verdict or _blank_or_none(image)
    except _DECODE_ERRORS:
        return FigureSkip.BROKEN
    except Image.DecompressionBombError:
        return FigureSkip.TOO_LARGE


def _is_raster(data: bytes) -> bool:
    is_webp = data.startswith(_WEBP_RIFF) and data[_WEBP_TAG_AT] == _WEBP_TAG
    return is_webp or data.startswith(_RASTER_MAGIC)


def _classify_svg(data: bytes, *, web: bool, max_pixels: int) -> FigureSkip:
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
    return classify_size(width, height, web=web, max_pixels=max_pixels) or FigureSkip.UNSUPPORTED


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


def data_uri_bytes(uri: str, *, max_bytes: int = MAX_FIGURE_BYTES) -> bytes | FigureSkip:
    """data URI 解出的字节；格式不对返回 BROKEN，明显超过上限的不解码，返回 TOO_LARGE。"""
    match = _DATA_URI.fullmatch(uri.strip())
    if match is None:
        return FigureSkip.BROKEN
    meta, payload = match.groups()
    if not meta.lower().endswith(";base64"):
        return urllib.parse.unquote_to_bytes(payload)
    payload = _WHITESPACE.sub("", payload)
    if len(payload) * _BASE64_RATIO > max_bytes:
        return FigureSkip.TOO_LARGE
    try:
        return base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        return FigureSkip.BROKEN


class FigureCollector:
    """插件逐处登记图片；同一张图只解码一次，判断用 limits 里的上限。

    limits.figure_keep > 0 时，有内容的图按文档顺序放进候选，留着原始字节；候选的总字节数
    不超过 MAX_KEPT_BYTES，放不下的那张起就不再放（照常登记，仍算有内容）。哪些是重复图要到
    最后才知道，所以先多留，kept_images 再挑：重复图不占 figure_keep 的名额。
    """

    def __init__(self, limits: ParseLimits, *, web: bool = False) -> None:
        self._limits = limits
        self._web = web
        self._notes: list[FigureNote] = []
        self._verdicts: dict[str, FigureSkip | None] = {}
        self._candidates: dict[str, bytes] = {}
        self._candidate_bytes = 0
        self._candidates_full = limits.figure_keep <= 0

    @property
    def limits(self) -> ParseLimits:
        return self._limits

    @property
    def saturated(self) -> bool:
        """检查满 figure_max_inspected 张不同的图了：取图费时的格式（PDF）可以直接记 over_limit。"""
        return len(self._verdicts) >= self._limits.figure_max_inspected

    def add_image(self, data: bytes, *, position: int, page: int | None = None) -> None:
        digest = hashlib.sha256(data).hexdigest()
        if digest not in self._verdicts:
            verdict = self._inspect(data)
            self._verdicts[digest] = verdict
            if verdict is None:
                self._keep_candidate(digest, data)
        self._notes.append(FigureNote(position, page, digest, self._verdicts[digest]))

    def _inspect(self, data: bytes) -> FigureSkip | None:
        if self.saturated:
            return FigureSkip.OVER_LIMIT
        return classify_image(
            data,
            web=self._web,
            max_bytes=self._limits.figure_max_bytes,
            max_pixels=self._limits.figure_max_pixels,
        )

    def _keep_candidate(self, digest: str, data: bytes) -> None:
        if self._candidates_full:
            return
        if self._candidate_bytes + len(data) > MAX_KEPT_BYTES:
            self._candidates_full = True  # 按文档顺序留：这张放不下，后面的小图也不再留
            return
        self._candidates[digest] = data
        self._candidate_bytes += len(data)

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
        data = data_uri_bytes(source, max_bytes=self._limits.figure_max_bytes)
        if isinstance(data, FigureSkip):
            self.add_skipped(data, position=position, page=page)
        else:
            self.add_image(data, position=position, page=page)

    def finish(self) -> tuple[FigureNote, ...]:
        """全部登记完之后调用：出现在 3 处及以上的有内容的图改记 repeated。"""
        repeated = _repeated_digests(self._notes)
        return tuple(
            replace(note, skip=FigureSkip.REPEATED)
            if note.skip is None and note.digest in repeated
            else note
            for note in self._notes
        )

    def kept_images(self) -> dict[str, bytes]:
        """全部登记完之后调用：要识别的图的原始字节，键是 sha256（和 FigureNote.digest 一致）。

        按文档顺序取最多 figure_keep 张不同的图；finish 里记成 repeated 的不留。figure_keep 为 0
        时为空。
        """
        repeated = _repeated_digests(self._notes)
        digests = (digest for digest in self._candidates if digest not in repeated)
        chosen = islice(digests, max(self._limits.figure_keep, 0))
        return {digest: self._candidates[digest] for digest in chosen}


def _repeated_digests(notes: Sequence[FigureNote]) -> set[str]:
    """同一张有内容的图出现在 3 处及以上（有页码的按页算，同一页算一处）就按重复图过滤。"""
    places: defaultdict[str, set[int]] = defaultdict(set)
    for index, note in enumerate(notes):
        if note.skip is None and note.digest is not None:
            places[note.digest].add(note.page if note.page is not None else -1 - index)
    return {digest for digest, seen in places.items() if len(seen) >= REPEATED_PLACES}


def insert_figure_blocks(
    blocks: Sequence[Block], notes: Iterable[FigureNote], digests: Collection[str]
) -> tuple[Block, ...]:
    """在图片原来的位置插 FIGURE 块：只插有内容、而且 sha256 在 digests 里的图。

    FigureNote.position 是图片在第几个块之前，等于 len(blocks) 的接在最后；同一位置有几张图，
    按 notes 的先后排；同一张图出现几处就插几个块，都指向同一个 sha256。
    """
    end = len(blocks)
    waiting: defaultdict[int, list[Block]] = defaultdict(list)
    for note in notes:
        if note.skip is None and note.digest is not None and note.digest in digests:
            figure = Block(BlockKind.FIGURE, "", page=note.page, figure=note.digest)
            waiting[min(max(note.position, 0), end)].append(figure)
    merged: list[Block] = []
    for index, block in enumerate(blocks):
        merged.extend(waiting.get(index, ()))
        merged.append(block)
    merged.extend(waiting.get(end, ()))
    return tuple(merged)


def figure_report(notes: Iterable[FigureNote]) -> dict[str, Any]:
    """parse_report.figures：found = content + filtered 之和 + unreadable 之和。"""
    counts = Counter(note.skip for note in notes)
    return {
        "found": sum(counts.values()),
        "content": counts[None],
        "filtered": {skip.value: counts[skip] for skip in FILTERED_SKIPS if counts[skip]},
        "unreadable": {skip.value: counts[skip] for skip in _UNREADABLE_SKIPS if counts[skip]},
    }


def _count(stats: object, key: str) -> int:
    value = stats.get(key) if isinstance(stats, Mapping) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _add_counts(
    base: object, extra: Mapping[str, int], skips: Iterable[FigureSkip]
) -> dict[str, int]:
    added = {skip.value: _count(base, skip.value) + extra.get(skip.value, 0) for skip in skips}
    return {code: count for code, count in added.items() if count}


def add_figure_stats(base: object, notes: Iterable[FigureNote]) -> dict[str, Any]:
    """在已有的 parse_report.figures 上加上 notes 的统计（OCR 页上的图片区域）；base 不是统计
    （如 None：图片文件、整份送 OCR 时本地统计作废）时只算 notes。"""
    extra = figure_report(notes)
    if not isinstance(base, Mapping):
        return extra
    return {
        **base,
        "found": _count(base, "found") + extra["found"],
        "content": _count(base, "content") + extra["content"],
        "filtered": _add_counts(base.get("filtered"), extra["filtered"], FILTERED_SKIPS),
        "unreadable": _add_counts(base.get("unreadable"), extra["unreadable"], _UNREADABLE_SKIPS),
    }


def stats_warnings(stats: Mapping[str, Any]) -> tuple[str, ...]:
    """按 parse_report.figures 出告警：有内容但没识别的、没取到的图各一条，数字是处数。"""
    content = _count(stats, "content")
    unreadable_counts = stats.get("unreadable")
    unreadable = sum(_count(unreadable_counts, skip.value) for skip in _UNREADABLE_SKIPS)
    warnings: list[str] = []
    if content:
        warnings.append(f"{NOT_DESCRIBED_WARNING}:{content}")
    if unreadable:
        warnings.append(f"{UNREADABLE_WARNING}:{unreadable}")
    return tuple(warnings)


def figure_warnings(notes: Iterable[FigureNote]) -> tuple[str, ...]:
    """有内容但没识别的图、没取到的图，各给一条告警，数字是出现的处数。"""
    return stats_warnings(figure_report(notes))


def refresh_figure_warnings(
    warnings: Iterable[str], stats: Mapping[str, Any], *, describing: bool
) -> tuple[str, ...]:
    """去掉已有的两条图片告警，按 stats 重算。

    describing：有图交给 figure 阶段识别时，「未识别」由那个阶段按结果算，这里不加。
    """
    kept = [code for code in warnings if not code.startswith(_OWN_WARNING_PREFIXES)]
    added = [
        code
        for code in stats_warnings(stats)
        if not (describing and code.startswith(_NOT_DESCRIBED_PREFIX))
    ]
    return (*kept, *added)
