"""带中文文本层的 PDF：Type0 字体、Identity-H 编码，字形号就是 Unicode 码位，ToUnicode 原样映射。

不嵌字体：只要文本层取得出字（PDFium 按 ToUnicode 取文字），显示成什么样无所谓。
每行一个 Tj，用 T* 换行，和排版软件导出的 PDF 一样一行一行出字；图片按 JPEG 原样存（DCTDecode）。
页面默认 A4 竖版，size 可以换成横版（如 16:9 的幻灯片 SLIDE_SIZE）。
"""

from __future__ import annotations

import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

__all__ = ["A4_SIZE", "MAX_LINE_CHARS", "SLIDE_SIZE", "PdfImage", "PdfPage", "cjk_pdf"]

A4_SIZE = (595, 842)  # 宽、高，单位磅
SLIDE_SIZE = (960, 540)  # 16:9 的幻灯片
_FONT_SIZE, _LEADING = 8, 14
_LEFT, _TOP_MARGIN = 40, 52
# 字宽都是 1000（一个字号宽），超出页宽的字 PDFium 取不到
MAX_LINE_CHARS = (A4_SIZE[0] - _LEFT * 2) // _FONT_SIZE
_BFCHAR_BATCH = 100  # 一段 beginbfchar 最多 100 条


@dataclass(frozen=True, slots=True)
class PdfImage:
    """页上的一张 JPEG：box 是页面上的 (x, y, 宽, 高)，左下角原点，单位磅。"""

    data: bytes
    width: int  # 像素
    height: int
    box: tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class PdfPage:
    """lines 为 None 是没有文本层的扫描页。"""

    lines: Sequence[str] | None
    images: Sequence[PdfImage] = ()


def _to_unicode(chars: Sequence[int]) -> bytes:
    batches = [
        chars[start : start + _BFCHAR_BATCH] for start in range(0, len(chars), _BFCHAR_BATCH)
    ]
    body = "".join(
        f"{len(batch)} beginbfchar\n"
        + "".join(f"<{code:04X}> <{code:04X}>\n" for code in batch)
        + "endbfchar\n"
        for batch in batches
    )
    return (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        "/CMapName /KbUcs def /CMapType 2 def\n"
        "1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
        f"{body}endcmap CMapName currentdict /CMap defineresource pop end end"
    ).encode("ascii")


def _stream(entries: bytes, data: bytes) -> bytes:
    return b"<< %s /Length %d >>\nstream\n%s\nendstream" % (entries, len(data), data)


def _font_objects(pages: Sequence[PdfPage]) -> dict[int, bytes]:
    used = sorted({ord(ch) for page in pages for line in page.lines or () for ch in line})
    return {
        3: b"<< /Type /Font /Subtype /Type0 /BaseFont /KbSans /Encoding /Identity-H "
        b"/DescendantFonts [4 0 R] /ToUnicode 5 0 R >>",
        4: b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /KbSans "
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> "
        b"/FontDescriptor 6 0 R /DW 1000 /CIDToGIDMap /Identity >>",
        5: _stream(b"", _to_unicode(used)),
        6: b"<< /Type /FontDescriptor /FontName /KbSans /Flags 4 /FontBBox [0 -200 1000 900] "
        b"/ItalicAngle 0 /Ascent 900 /Descent -200 /CapHeight 700 /StemV 80 >>",
    }


def _text_ops(lines: Sequence[str], size: tuple[int, int]) -> list[bytes]:
    width, height = size
    max_chars = (width - _LEFT * 2) // _FONT_SIZE
    too_long = [line for line in lines if len(line) > max_chars]
    if too_long:
        raise ValueError(f"一行最多 {max_chars} 个字: {too_long}")
    ops = [b"BT /F1 %d Tf %d TL %d %d Td" % (_FONT_SIZE, _LEADING, _LEFT, height - _TOP_MARGIN)]
    ops += [b"<%s> Tj T*" % "".join(f"{ord(ch):04X}" for ch in line).encode() for line in lines]
    return [*ops, b"ET"]


def _page_objects(
    page: PdfPage, first_id: int, size: tuple[int, int]
) -> tuple[dict[int, bytes], int]:
    """一页的内容流、图片和页对象；返回（对象，页对象号）。"""
    objects: dict[int, bytes] = {}
    ops = _text_ops(page.lines, size) if page.lines is not None else []
    refs: list[bytes] = []
    next_id = first_id
    for number, image in enumerate(page.images):
        entries = b"/Type /XObject /Subtype /Image /Width %d /Height %d " % (
            image.width,
            image.height,
        )
        objects[next_id] = _stream(
            entries + b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode", image.data
        )
        refs.append(b"/X%d %d 0 R" % (number, next_id))
        x, y, width, height = image.box
        ops.append(b"q %d 0 0 %d %d %d cm /X%d Do Q" % (width, height, x, y, number))
        next_id += 1
    content_id, page_id = next_id, next_id + 1
    objects[content_id] = _stream(b"", b"\n".join(ops))
    xobjects = b" /XObject << %s >>" % b" ".join(refs) if refs else b""
    objects[page_id] = (
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] "
        b"/Resources << /Font << /F1 3 0 R >>%s >> /Contents %d 0 R >>"
        % (*size, xobjects, content_id)
    )
    return objects, page_id


def _assemble(objects: Mapping[int, bytes]) -> bytes:
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for number in sorted(objects):
        offsets[number] = out.tell()
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, objects[number]))
    xref = out.tell()
    size = max(objects) + 1
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % size)
    for number in range(1, size):
        out.write(b"%010d 00000 n \n" % offsets[number])
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\n" % size)
    out.write(b"startxref\n%d\n%%%%EOF\n" % xref)
    return out.getvalue()


def cjk_pdf(pages: Sequence[PdfPage], *, size: tuple[int, int] = A4_SIZE) -> bytes:
    objects: dict[int, bytes] = {1: b"<< /Type /Catalog /Pages 2 0 R >>", **_font_objects(pages)}
    kids: list[int] = []
    for page in pages:
        page_objects, page_id = _page_objects(page, max(objects) + 1, size)
        objects.update(page_objects)
        kids.append(page_id)
    refs = b" ".join(b"%d 0 R" % kid for kid in kids)
    objects[2] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (refs, len(kids))
    return _assemble(objects)
