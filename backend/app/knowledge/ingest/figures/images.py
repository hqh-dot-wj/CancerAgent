"""送模型前的图片处理（docs/design/knowledge-figures-v1.md 第 3.2 节「F3 送模型前再处理」）。

解析阶段把要识别的图片处理好再存进对象存储（parsed_figure_key），figure 阶段原样读出来送模型。
存的只有 PNG、JPEG 两种，读的时候靠魔数分辨。
"""

from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

__all__ = ["JPEG_MIME", "PNG_MIME", "NormalizedImage", "normalize_image", "sniff_mime"]

PNG_MIME = "image/png"
JPEG_MIME = "image/jpeg"
MAX_SIDE = 2048  # 长边缩到这么多像素以内；小图不放大
JPEG_QUALITY = 85
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_DECODE_ERRORS = (
    UnidentifiedImageError,
    OSError,
    ValueError,
    SyntaxError,
    EOFError,
    Image.DecompressionBombError,
)


@dataclass(frozen=True, slots=True)
class NormalizedImage:
    data: bytes
    mime_type: str  # PNG_MIME 或 JPEG_MIME


def sniff_mime(data: bytes) -> str | None:
    """处理过的图片只会是 PNG 或 JPEG；别的返回 None。"""
    if data.startswith(_PNG_MAGIC):
        return PNG_MIME
    if data.startswith(_JPEG_MAGIC):
        return JPEG_MIME
    return None


def normalize_image(data: bytes, *, max_pixels: int) -> NormalizedImage | None:
    """重新编码成送模型的图；解不开、宽×高超过 max_pixels 时返回 None。

    先只读尺寸，超限的不解码；GIF 这类多帧图只取第一帧；按 EXIF 方向转正后丢掉全部元数据
    （EXIF、ICC、注释），送出去的图不带拍摄地点这类信息；长边缩到 MAX_SIDE 以内；
    有透明通道的存 PNG，其余转 RGB 存 JPEG。
    """
    try:
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
            if width * height > max_pixels:
                return None
            return _encode(_upright(image))
    except _DECODE_ERRORS:
        return None


def _upright(image: Image.Image) -> Image.Image:
    """当前帧（刚打开时是第一帧）转正、换成 RGB 或 RGBA、缩小，再拷进一张不带元数据的新图。"""
    frame = ImageOps.exif_transpose(image)  # 没有方向信息时返回当前帧的拷贝
    frame = frame.convert("RGBA" if frame.has_transparency_data else "RGB")
    frame.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    # convert、thumbnail 都会带上原图的 info（ICC、注释等），保存时可能写回去：只拷像素
    return Image.frombytes(frame.mode, frame.size, frame.tobytes())


def _encode(image: Image.Image) -> NormalizedImage:
    buffer = io.BytesIO()
    if image.mode == "RGBA":
        image.save(buffer, format="PNG")
        return NormalizedImage(buffer.getvalue(), PNG_MIME)
    image.save(buffer, format="JPEG", quality=JPEG_QUALITY)
    return NormalizedImage(buffer.getvalue(), JPEG_MIME)
