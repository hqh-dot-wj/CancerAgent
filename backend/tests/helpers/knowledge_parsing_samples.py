"""解析测试用的样例文件：全部在测试里现场生成，不往仓库里放二进制样例。"""

from __future__ import annotations

import base64
import hashlib
import io
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageDraw

CFB_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
_CFB_SECTOR = 512
_CFB_DIRECTORY_ENTRY = 128
_CFB_NAME_FIELD = 64

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(17)
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(16)
BMP = b"BM" + bytes(12) + (40).to_bytes(4, "little") + bytes(36)
TIFF_LE = b"II*\x00" + bytes(12)
TIFF_BE = b"MM\x00*" + bytes(12)
WEBP = b"RIFF" + (64).to_bytes(4, "little") + b"WEBPVP8 " + bytes(16)

CONTENT_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
DOCX_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
ROOT_RELS = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    b'<Relationship Id="rId1" Target="word/document.xml" Type="http://schemas.openxmlformats.org'
    b'/officeDocument/2006/relationships/officeDocument"/></Relationships>'
)


def figure_image(
    width: int = 300, height: int = 200, *, color: str = "steelblue", fmt: str = "PNG"
) -> bytes:
    """一张有内容的图：白底上一个色块、一个橙色圆。color 不同，字节（摘要）就不同。"""
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((width // 10, height // 10, width // 2, height * 9 // 10), fill=color)
    draw.ellipse((width // 2, height // 4, width * 9 // 10, height * 3 // 4), fill="orange")
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    return buffer.getvalue()


def digest(data: bytes) -> str:
    """图片原始字节的 sha256：和 FigureNote.digest、ParsedDocument.figure_images 的键一致。"""
    return hashlib.sha256(data).hexdigest()


def data_uri(data: bytes, mime: str = "image/png") -> str:
    """内嵌在 md、html 里的 base64 图片地址。"""
    return f"data:{mime};base64," + base64.b64encode(data).decode()


@dataclass(frozen=True, slots=True)
class PdfPicture:
    """画在 PDF 页上的一张图。

    jpeg 为 True 时 data 是 JPEG 文件，按 DCTDecode 原样存；否则是未压缩的 RGB 像素，
    长度可以故意给短，造一张取不出来的图。in_form 为 True 时先包进 Form XObject 再画。
    """

    data: bytes
    width: int
    height: int
    jpeg: bool = True
    in_form: bool = False


def saved(document: Any) -> bytes:
    """python-docx、python-pptx、openpyxl 的文档对象都能存进字节流。"""
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def content_types(*overrides: tuple[str, str]) -> bytes:
    items = "".join(
        f'<Override PartName="{part}" ContentType="{kind}"/>' for part, kind in overrides
    )
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="{CONTENT_TYPES_NS}">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f"{items}</Types>"
    ).encode()


def zip_bytes(entries: Mapping[str, bytes], *, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def with_entry(package: bytes, name: str, payload: bytes) -> bytes:
    """在现成的 OOXML 包里追加一个条目（默认 deflate 压缩）。"""
    buffer = io.BytesIO(package)
    with zipfile.ZipFile(buffer, "a", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, payload)
    return buffer.getvalue()


def mark_entries_encrypted(package: bytes) -> bytes:
    """把中央目录里每个条目的「已加密」标志位置上：zipfile 写不出加密条目，只能改字节。"""
    data = bytearray(package)
    index = data.find(b"PK\x01\x02")
    while index != -1:
        data[index + 8] |= 0x01  # 中央目录头第 8 字节起是通用标志位
        index = data.find(b"PK\x01\x02", index + 4)
    return bytes(data)


def cfb_bytes(*streams: str) -> bytes:
    """只有文件头和目录项名的 CFB 复合文件：够插件区分「加了密码的 OOXML」和「旧版 Office」。"""
    names = (name.encode("utf-16-le").ljust(_CFB_NAME_FIELD, b"\x00") for name in streams)
    entries = b"".join(name.ljust(_CFB_DIRECTORY_ENTRY, b"\x00") for name in names)
    header = CFB_MAGIC.ljust(_CFB_SECTOR, b"\x00")
    return header + entries.ljust(_CFB_SECTOR, b"\x00")


def pdf_bytes(
    pages: Sequence[str | None],
    *,
    encrypted: bool = False,
    pictures: Mapping[int, Sequence[PdfPicture]] | None = None,
) -> bytes:
    """每个元素是一页：字符串是这页的文本层（换行原样保留），None 是没有文本层的扫描页。

    encrypted=True 时加一个口令校验值对不上的 /Encrypt 字典，PDFium 会报「密码错误」。
    pictures 按页序号（从 0 开始）给出画在这一页上的图。
    """
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    kids: list[int] = []
    next_id = 4 + len(pages) * 2  # 页和内容流之后的对象号留给图片
    for index, text in enumerate(pages):
        content_id, page_id = 4 + index * 2, 5 + index * 2
        stream = b"" if text is None else b"BT /F1 12 Tf 72 720 Td (%s) Tj ET" % _pdf_string(text)
        on_page = (pictures or {}).get(index, ())
        xobjects, draws, next_id = _page_pictures(objects, on_page, next_id)
        if draws:
            stream += b"\n" + draws
        objects[content_id] = b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream)
        objects[page_id] = (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 3 0 R >>%s >> /Contents %d 0 R >>" % (xobjects, content_id)
        )
        kids.append(page_id)
    refs = b" ".join(b"%d 0 R" % kid for kid in kids)
    objects[2] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (refs, len(kids))
    trailer = b""
    if encrypted:
        encrypt_id = max(objects) + 1
        owner, user = b"ab" * 32, b"cd" * 32  # 随便写的校验值：空口令对不上，就要求输入密码
        objects[encrypt_id] = b"<< /Filter /Standard /V 1 /R 2 /O <%s> /U <%s> /P -4 >>" % (
            owner,
            user,
        )
        trailer = b" /Encrypt %d 0 R /ID [<%s> <%s>]" % (encrypt_id, b"01" * 16, b"01" * 16)
    return _assemble_pdf(objects, trailer)


def _pdf_stream(entries: bytes, data: bytes) -> bytes:
    return b"<< %s /Length %d >>\nstream\n%s\nendstream" % (entries, len(data), data)


def _page_pictures(
    objects: dict[int, bytes], pictures: Sequence[PdfPicture], next_id: int
) -> tuple[bytes, bytes, int]:
    """把图片写成 XObject；返回 (页资源里的 /XObject 项, 画图的内容流, 下一个空闲对象号)。"""
    refs: list[bytes] = []
    draws: list[bytes] = []
    for number, picture in enumerate(pictures):
        image = b"/Type /XObject /Subtype /Image /Width %d /Height %d " % (
            picture.width,
            picture.height,
        )
        image += b"/ColorSpace /DeviceRGB /BitsPerComponent 8"
        if picture.jpeg:
            image += b" /Filter /DCTDecode"
        objects[next_id] = _pdf_stream(image, picture.data)
        target, next_id = next_id, next_id + 1
        if picture.in_form:
            form = b"/Type /XObject /Subtype /Form /BBox [0 0 1 1] "
            form += b"/Resources << /XObject << /Im0 %d 0 R >> >>" % target
            objects[next_id] = _pdf_stream(form, b"/Im0 Do")
            target, next_id = next_id, next_id + 1
        refs.append(b"/X%d %d 0 R" % (number, target))
        draws.append(b"q 200 0 0 150 72 %d cm /X%d Do Q" % (100 + number * 160, number))
    xobjects = b" /XObject << %s >>" % b" ".join(refs) if refs else b""
    return xobjects, b"\n".join(draws), next_id


def _pdf_string(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return escaped.replace("\n", "\\n").encode("latin-1")


def _assemble_pdf(objects: Mapping[int, bytes], trailer_extra: bytes) -> bytes:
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
    out.write(b"trailer\n<< /Size %d /Root 1 0 R%s >>\n" % (size, trailer_extra))
    out.write(b"startxref\n%d\n%%%%EOF\n" % xref)
    return out.getvalue()
