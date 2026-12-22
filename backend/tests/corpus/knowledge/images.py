"""样本里的合成图片：只画色块和线条，不写字（Pillow 的默认字体没有中文）。

内容图要过本地分类（knowledge-figures-v1.md 第 4 节）：边长不小于 48、面积不小于 96×96、
长宽比不超过 12、不是纯色；装饰图故意做成不满足其中一条。
"""

from __future__ import annotations

import io
from collections.abc import Sequence

from PIL import Image, ImageDraw

__all__ = [
    "bar_chart",
    "blank",
    "divider",
    "encoded",
    "flow_diagram",
    "logo",
    "screenshot",
    "texture",
]


def encoded(image: Image.Image, fmt: str = "PNG") -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    return buffer.getvalue()


def bar_chart(
    values: Sequence[int], *, color: str = "steelblue", size: tuple[int, int] = (480, 320)
) -> Image.Image:
    """柱状图：坐标轴、刻度线、一组柱子，柱顶连一条折线。"""
    width, height = size
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    left, bottom = 40, height - 30
    draw.line((left, 20, left, bottom), fill="black", width=2)
    draw.line((left, bottom, width - 20, bottom), fill="black", width=2)
    for tick in range(bottom - 50, 20, -50):
        draw.line((left - 5, tick, width - 20, tick), fill="lightgray")
    step = (width - left - 40) // max(len(values), 1)
    tops: list[tuple[int, int]] = []
    for index, value in enumerate(values):
        x0 = left + 20 + index * step
        top = bottom - value
        draw.rectangle((x0, top, x0 + step // 2, bottom), fill=color)
        tops.append((x0 + step // 4, top - 10))
    draw.line(tops, fill="orange", width=3)
    return image


def screenshot(*, accent: str = "royalblue", rows: int = 4) -> Image.Image:
    """界面截图：标题栏、侧边菜单、表单行、按钮，再加两个红框标注。"""
    image = Image.new("RGB", (640, 400), "whitesmoke")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 640, 40), fill=accent)
    draw.rectangle((0, 40, 120, 400), fill="gainsboro")
    for row in range(rows):
        top = 70 + row * 60
        draw.rectangle((150, top, 300, top + 30), fill="silver")
        draw.rectangle((320, top, 600, top + 30), outline="gray", fill="white")
    draw.rectangle((500, 340, 600, 375), fill=accent)
    draw.rectangle((145, 65, 605, 105), outline="red", width=3)
    draw.rectangle((495, 335, 605, 380), outline="red", width=3)
    return image


def flow_diagram(steps: int = 4) -> Image.Image:
    """流程图：一排方框，框之间带箭头。"""
    image = Image.new("RGB", (720, 200), "white")
    draw = ImageDraw.Draw(image)
    for step in range(steps):
        x0 = 20 + step * 175
        draw.rounded_rectangle((x0, 60, x0 + 130, 140), radius=12, outline="navy", width=3)
        if step < steps - 1:
            draw.line((x0 + 130, 100, x0 + 170, 100), fill="navy", width=3)
            draw.polygon([(x0 + 170, 100), (x0 + 160, 92), (x0 + 160, 108)], fill="navy")
    return image


def logo(size: tuple[int, int] = (200, 200), *, color: str = "crimson") -> Image.Image:
    """标志：色块加一个白圆。小尺寸时按图标过滤，大尺寸出现 3 处以上按重复图过滤。"""
    width, height = size
    image = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(image)
    draw.ellipse((width // 4, height // 4, width * 3 // 4, height * 3 // 4), fill="white")
    return image


def texture() -> Image.Image:
    """背景纹理：本地分类看不出是装饰图，要靠视觉模型判断。"""
    image = Image.new("RGB", (400, 300), "lavender")
    draw = ImageDraw.Draw(image)
    for offset in range(-300, 400, 24):
        draw.line((offset, 0, offset + 300, 300), fill="thistle", width=6)
    return image


def divider() -> Image.Image:
    """分隔条：够高、够大，不算小图，但长宽比远超 12。"""
    image = Image.new("RGB", (1200, 60), "white")
    ImageDraw.Draw(image).rectangle((0, 24, 1200, 36), fill="teal")
    return image


def blank() -> Image.Image:
    return Image.new("RGB", (300, 200), "white")
