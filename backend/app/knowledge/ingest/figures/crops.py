"""OCR 页上的图片区域：记录、裁剪与登记（docs/design/knowledge-figures-v1.md 第 3.1 节 F4）。

- OCR 作业完成时，版面里有区域的 IMAGE（ParsedLayoutBlock.region，0–1 的比例）记成 FigureRegion，
  随结果写进 ocr/{n}.json（dump_regions / load_regions）；
- 全部作业完成、和本地页合并时（ingest/ocr_figures.py）才裁：按 4 倍渲染原文件对应页 → 按比例
  裁出 → 定输出尺寸 → 编码成 PNG，交给 FigureCollector，和本地图同一套判断（空白、重复、
  检查上限、留图上限）。没给区域的记 broken；
- 尺寸按 2 倍（144 DPI，F4 起一直用的倍率）算：太小、太细的直接记 small、thin，不因为渲染倍率
  提高就把小图标放进来；大图输出 2 倍的尺寸，送模型的 Token 和以前一样；2 倍下长边不到
  MIN_DETAIL_SIDE 的小图表，用 4 倍的实际像素输出到 MIN_DETAIL_SIDE（不超过 4 倍的像素）。
  2026-12-21 实测一张研报侧栏的股价图，2 倍只有 288×202 像素，坐标轴数字模型读不准；
- 单张图片文件整份送 OCR 时不裁区域，整张图本身登记成第 1 页开头的一处图片（whole_image）。

渲染倍率、缩小和 PNG 编码的参数都固定，只取决于页面：同一文件重新解析得到同样的字节、同样的
sha256，figure 阶段按摘要沿用旧描述。纯 CPU 计算，调用方放进线程里跑。
"""

from __future__ import annotations

import io
import logging
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from typing import Any

from PIL import Image

from app.knowledge.ingest.parsing.figures import FigureCollector, classify_size
from app.knowledge.ingest.parsing.ir import FigureNote, FigureSkip
from app.knowledge.ingest.parsing.limits import ParseLimits
from app.knowledge.ingest.parsing.plugins import pdf

__all__ = [
    "BASE_SCALE",
    "MAX_CROP_SIDE",
    "MAX_RENDER_SIDE",
    "MIN_DETAIL_SIDE",
    "RENDER_SCALE",
    "Collected",
    "FigureRegion",
    "collect_crops",
    "crop_png",
    "dump_regions",
    "load_regions",
    "output_side",
    "pixel_box",
    "whole_image",
]

logger = logging.getLogger(__name__)

RENDER_SCALE = 4.0  # PDF 的 1 个单位（1/72 英寸）渲染成 4 像素，即 288 DPI
BASE_SCALE = 2.0  # 判断小图、细条和大图的输出尺寸按 2 倍（144 DPI）算
MIN_DETAIL_SIDE = 1024  # 2 倍下长边不到它的图，用 4 倍的像素输出到这么大
MAX_RENDER_SIDE = 4096  # 页面长边超过这么多像素时整页缩小：超大幅面的页不会占满内存
MAX_CROP_SIDE = 2048  # 和送模型前的处理（figures/images.MAX_SIDE）一致，裁出来的图先缩到这么大
_BASE_RATIO = BASE_SCALE / RENDER_SCALE
_SIZE_SKIPS = frozenset({FigureSkip.SMALL, FigureSkip.THIN})
_PNG_COMPRESS_LEVEL = 6
_FIRST_PAGE = 1

type Box = tuple[float, float, float, float]
type Collected = tuple[tuple[FigureNote, ...], dict[str, bytes]]


@dataclass(frozen=True, slots=True)
class FigureRegion:
    """OCR 版面里的一处图片。"""

    position: int  # 图片在第几个块之前（从 0 开始）：作业结果里按作业内的块序号，合并时换成全局序号
    page: int  # 原文页码，从 1 开始
    box: Box | None  # (x0, y0, x1, y1)，原点在左上角的 0–1 比例；上游没给区域时为 None


# ---------------------------------------------------------------- ocr/{n}.json 里的记录


def _dump_region(region: FigureRegion) -> dict[str, Any]:
    item: dict[str, Any] = {"i": region.position, "p": region.page}
    if region.box is not None:
        item["r"] = list(region.box)
    return item


def dump_regions(regions: Iterable[FigureRegion]) -> list[dict[str, Any]]:
    return [_dump_region(region) for region in regions]


def _load_region(item: Mapping[str, Any]) -> FigureRegion:
    raw = item.get("r")
    box: Box | None = None
    if raw is not None:
        x0, y0, x1, y1 = (float(value) for value in raw)
        box = (x0, y0, x1, y1)
    return FigureRegion(int(item["i"]), int(item["p"]), box)


def load_regions(raw: object) -> tuple[FigureRegion, ...]:
    """没有这一项（F4 之前写的结果）时为空；格式不对时抛 ValueError。"""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError("图片区域应是数组")
    try:
        return tuple(_load_region(item) for item in raw)
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise ValueError(f"图片区域格式不对: {exc}") from exc


# ---------------------------------------------------------------- 裁剪


def pixel_box(size: tuple[int, int], box: Box) -> tuple[int, int, int, int] | None:
    """比例换成像素 (left, top, right, bottom)：向外取整、夹在图内；裁不出像素时为 None。"""
    width, height = size
    x0, y0, x1, y1 = box
    left, top = max(math.floor(x0 * width), 0), max(math.floor(y0 * height), 0)
    right, bottom = min(math.ceil(x1 * width), width), min(math.ceil(y1 * height), height)
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def output_side(rendered_side: int) -> int:
    """裁出来的图（按 RENDER_SCALE 渲染）的长边该缩到多少：见模块说明，只缩不放。"""
    base_side = round(rendered_side * _BASE_RATIO)
    return min(max(base_side, MIN_DETAIL_SIDE), rendered_side, MAX_CROP_SIDE)


def _size_skip(pixels: tuple[int, int, int, int]) -> FigureSkip | None:
    left, top, right, bottom = pixels
    width, height = round((right - left) * _BASE_RATIO), round((bottom - top) * _BASE_RATIO)
    skip = classify_size(width, height)
    return skip if skip in _SIZE_SKIPS else None


def crop_png(image: Image.Image, box: Box) -> bytes | FigureSkip:
    """从整页图上裁出区域，缩到 output_side，编码成 PNG。

    裁不出像素、按 2 倍算太小时为 small，太细时为 thin。
    """
    pixels = pixel_box(image.size, box)
    if pixels is None:
        return FigureSkip.SMALL
    skip = _size_skip(pixels)
    if skip is not None:
        return skip
    crop = image.crop(pixels)
    side = output_side(max(crop.size))
    crop.thumbnail((side, side), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    crop.save(buffer, format="PNG", compress_level=_PNG_COMPRESS_LEVEL)
    return buffer.getvalue()


def _add_region(
    collector: FigureCollector, region: FigureRegion, found: bytes | FigureSkip
) -> None:
    if isinstance(found, FigureSkip):
        collector.add_skipped(found, position=region.position, page=region.page)
    else:
        collector.add_image(found, position=region.position, page=region.page)


def _crop_one(image: Image.Image | None, region: FigureRegion) -> bytes | FigureSkip:
    if image is None or region.box is None:
        return FigureSkip.BROKEN
    try:
        return crop_png(image, region.box)
    except Exception:  # Pillow 偶尔抛不常见的异常：只丢这一处
        logger.warning("OCR 页第 %d 页的图片区域裁不出来", region.page, exc_info=True)
        return FigureSkip.BROKEN


def _add_page(
    collector: FigureCollector, regions: Sequence[FigureRegion], image: Image.Image | None
) -> None:
    for region in regions:
        _add_region(collector, region, _crop_one(image, region))


def _crop_pages(
    data: bytes, boxed: Mapping[int, Sequence[FigureRegion]], collector: FigureCollector
) -> None:
    """逐页渲染、裁图；检查满 figure_max_inspected 张不同的图后不再渲染，剩下的记 over_limit。"""
    pending = dict(boxed)
    skip = FigureSkip.OVER_LIMIT
    rendered = pdf.render_pages(data, sorted(boxed), scale=RENDER_SCALE, max_side=MAX_RENDER_SIDE)
    try:
        with closing(rendered):
            for number, image in rendered:
                _add_page(collector, pending.pop(number), image)
                if collector.saturated:
                    break
    except Exception:  # 原文件打不开、页码对不上：剩下的都记 broken，不让整份文档失败
        logger.warning("渲染 OCR 页裁图失败", exc_info=True)
        skip = FigureSkip.BROKEN
    for regions in pending.values():
        for region in regions:
            collector.add_skipped(skip, position=region.position, page=region.page)


def collect_crops(data: bytes, regions: Iterable[FigureRegion], limits: ParseLimits) -> Collected:
    """PDF：按版面顺序（页码、块序号）裁出各处图片并登记。

    返回 (各处图片的登记, 要识别的图片 PNG 字节)；后者按页序最多 limits.figure_keep 张不同的图，
    键是 PNG 字节的 sha256，和 FigureNote.digest 一致。没有区域的不渲染，记 broken。
    """
    collector = FigureCollector(limits)
    boxed: defaultdict[int, list[FigureRegion]] = defaultdict(list)
    for region in sorted(regions, key=lambda item: (item.page, item.position)):
        if region.box is None:
            collector.add_skipped(FigureSkip.BROKEN, position=region.position, page=region.page)
        else:
            boxed[region.page].append(region)
    if boxed:
        _crop_pages(data, boxed, collector)
    return collector.finish(), collector.kept_images()


def whole_image(data: bytes, limits: ParseLimits) -> Collected:
    """单张图片文件：整张图登记成第 1 页开头的一处图片，摘要是原文件字节的 sha256。"""
    collector = FigureCollector(limits)
    collector.add_image(data, position=0, page=_FIRST_PAGE)
    return collector.finish(), collector.kept_images()
