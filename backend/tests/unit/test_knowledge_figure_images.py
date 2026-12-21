"""F3 送模型前的图片处理：normalize_image（knowledge-figures-v1.md 第 3.2 节）。"""

from __future__ import annotations

import io
import struct
import zlib

import pytest
from PIL import ExifTags, Image, ImageDraw, ImageFile

from app.knowledge.ingest.figures.images import (
    JPEG_MIME,
    MAX_SIDE,
    PNG_MIME,
    NormalizedImage,
    normalize_image,
    sniff_mime,
)
from tests.helpers.knowledge_parsing_samples import figure_image

pytestmark = pytest.mark.unit

LIMIT = 40_000_000
RED = (200, 30, 30, 255)


def _encoded(image: Image.Image, fmt: str, **params: object) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **params)
    return buffer.getvalue()


def _normalize(data: bytes) -> tuple[NormalizedImage, Image.Image]:
    """处理结果和解码后的图；处理结果必须能按魔数认出类型。"""
    result = normalize_image(data, max_pixels=LIMIT)
    assert result is not None
    assert sniff_mime(result.data) == result.mime_type
    image = Image.open(io.BytesIO(result.data))
    image.load()
    return result, image


def _is_red(pixel: object) -> bool:
    assert isinstance(pixel, tuple)
    red, green, blue = (int(value) for value in pixel[:3])
    return red > 180 and green < 80 and blue < 80


def _transparent_drawing() -> Image.Image:
    image = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((60, 40, 240, 160), fill=RED)
    return image


@pytest.mark.parametrize(
    "data",
    [
        figure_image(),
        figure_image(fmt="JPEG"),
        _encoded(Image.new("CMYK", (300, 200), (0, 255, 255, 0)), "JPEG"),
        _encoded(Image.new("L", (300, 200), 128), "PNG"),
        _encoded(Image.new("RGB", (300, 200), "steelblue").convert("P"), "PNG"),
    ],
)
def test_opaque_image_becomes_rgb_jpeg(data: bytes) -> None:
    result, image = _normalize(data)
    assert result.mime_type == JPEG_MIME
    assert (image.format, image.mode, image.size) == ("JPEG", "RGB", (300, 200))


def test_transparent_png_stays_png_with_alpha() -> None:
    result, image = _normalize(_encoded(_transparent_drawing(), "PNG"))
    assert result.mime_type == PNG_MIME
    assert (image.format, image.mode, image.size) == ("PNG", "RGBA", (300, 200))
    assert image.getpixel((0, 0)) == (0, 0, 0, 0)
    assert image.getpixel((150, 100)) == RED


def test_gif_with_transparency_becomes_png() -> None:
    result, image = _normalize(_encoded(_transparent_drawing(), "GIF"))
    assert result.mime_type == PNG_MIME
    assert image.mode == "RGBA"
    pixel = image.getpixel((0, 0))
    assert isinstance(pixel, tuple)
    assert pixel[3] == 0
    assert _is_red(image.getpixel((150, 100)))


def test_animated_gif_keeps_first_frame() -> None:
    frames = [Image.new("RGB", (120, 80), color) for color in ("red", "blue", "green")]
    data = _encoded(frames[0], "GIF", save_all=True, append_images=frames[1:], duration=100)
    assert getattr(Image.open(io.BytesIO(data)), "n_frames", 1) == len(frames)
    _, image = _normalize(data)
    assert getattr(image, "n_frames", 1) == 1
    assert image.size == (120, 80)
    assert _is_red(image.getpixel((60, 40)))


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ((4096, 1024), (MAX_SIDE, 512)),
        ((1024, 4096), (512, MAX_SIDE)),
        ((MAX_SIDE, 100), (MAX_SIDE, 100)),
        ((300, 200), (300, 200)),  # 小图不放大
    ],
)
def test_long_side_is_shrunk_to_max_side(size: tuple[int, int], expected: tuple[int, int]) -> None:
    _, image = _normalize(_encoded(Image.new("RGB", size, "steelblue"), "PNG"))
    assert image.size == expected


def test_exif_orientation_is_applied_and_metadata_dropped() -> None:
    image = Image.new("RGB", (300, 200), "white")
    ImageDraw.Draw(image).rectangle((0, 0, 60, 40), fill="red")  # 左上角一个红块
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = 6  # 看的时候要顺时针转 90°
    exif[ExifTags.Base.Make] = "SecretCam"
    exif[ExifTags.IFD.GPSInfo] = {
        ExifTags.GPS.GPSLatitudeRef: "N",
        ExifTags.GPS.GPSLatitude: (30.0, 15.0, 0.0),
    }
    data = _encoded(
        image, "JPEG", exif=exif, icc_profile=b"fake-icc-profile", comment=b"secret-comment"
    )
    source = Image.open(io.BytesIO(data))
    assert source.getexif().get_ifd(ExifTags.IFD.GPSInfo)  # 原图确实带着拍摄地点
    result, out = _normalize(data)
    assert result.mime_type == JPEG_MIME
    assert out.size == (200, 300)  # 转正后宽高互换
    assert _is_red(out.getpixel((185, 20)))  # 左上角转到了右上角
    assert dict(out.getexif()) == {}
    assert not {"exif", "icc_profile", "comment", "xmp"} & set(out.info)
    for secret in (b"SecretCam", b"secret-comment", b"fake-icc-profile"):
        assert secret not in result.data


def test_transparent_png_drops_metadata() -> None:
    data = _encoded(_transparent_drawing(), "PNG", icc_profile=b"fake-icc-profile")
    assert "icc_profile" in Image.open(io.BytesIO(data)).info
    result, image = _normalize(data)
    assert result.mime_type == PNG_MIME
    assert "icc_profile" not in image.info
    assert b"fake-icc-profile" not in result.data


def test_too_many_pixels_is_rejected() -> None:
    data = figure_image()  # 300×200
    assert normalize_image(data, max_pixels=300 * 200 - 1) is None
    assert normalize_image(data, max_pixels=300 * 200) is not None


def _chunk(kind: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(kind + payload)
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


def _fake_png(width: int, height: int) -> bytes:
    """尺寸写多大都行、像素数据是假的 PNG：Pillow 打开时只读到尺寸，解码才出错。"""
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8 位 RGB
    chunks = _chunk(b"IHDR", header) + _chunk(b"IDAT", bytes(16)) + _chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + chunks


def test_pixel_limit_is_checked_before_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    loads: list[object] = []

    def refuse(self: object) -> None:
        loads.append(self)
        raise OSError("不该解码")

    monkeypatch.setattr(ImageFile.ImageFile, "load", refuse)
    huge = _fake_png(8000, 8000)  # 6400 万像素：超过上限，但没到 Pillow 的解压炸弹阈值
    assert normalize_image(huge, max_pixels=LIMIT) is None
    assert loads == []  # 只读了尺寸
    assert normalize_image(huge, max_pixels=8000 * 8000) is None  # 没超限才去解码
    assert len(loads) == 1


def test_decompression_bomb_returns_none() -> None:
    # 6 亿像素：超过 Pillow 的解压炸弹阈值，打开时就报错
    assert normalize_image(_fake_png(30_000, 20_000), max_pixels=10**12) is None


_JPEG = figure_image(fmt="JPEG")


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not an image at all",
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 64,
        _JPEG[: len(_JPEG) // 2],  # 截短的 JPEG：能读到尺寸，解码时出错
        _fake_png(300, 200),  # 像素数据是假的
        b"<?xml version='1.0'?><svg xmlns='http://www.w3.org/2000/svg' width='300' height='200'/>",
    ],
)
def test_unreadable_data_returns_none(data: bytes) -> None:
    assert normalize_image(data, max_pixels=LIMIT) is None
