"""图片插件：只核对魔数和文件头，不取文字；整份送 OCR 由解析计划决定。

matches 拿不到文件名，所以只要是受支持的任一种图片格式就算通过，不要求和扩展名一一对应。
"""

from __future__ import annotations

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing.ir import ParsedDocument
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits
from app.knowledge.ingest.parsing.registry import HEAD_BYTES, IMAGE_EXTENSIONS

__all__ = ["ImagePlugin"]

_PNG = b"\x89PNG\r\n\x1a\n"
_PNG_IHDR = b"IHDR"
_PNG_IHDR_AT = slice(12, 16)  # 签名之后第一个块必须是 IHDR
_BMP = b"BM"
_BMP_DIB_SIZE_AT = slice(14, 18)
# BITMAPCOREHEADER、BITMAPINFOHEADER、V2、V3、OS/2 v2、V4、V5 的头长；「BM」只有两个字节，太容易撞上
_BMP_DIB_SIZES = frozenset({12, 40, 52, 56, 64, 108, 124})
_RIFF = b"RIFF"
_WEBP = b"WEBP"
_WEBP_AT = slice(8, 12)
_JPEG_TIFF = (b"\xff\xd8\xff", b"II*\x00", b"MM\x00*")


class ImagePlugin:
    name = "image"
    extensions = IMAGE_EXTENSIONS

    def matches(self, head: bytes) -> bool:
        if head.startswith(_PNG):
            return head[_PNG_IHDR_AT] == _PNG_IHDR
        if head.startswith(_BMP):
            return int.from_bytes(head[_BMP_DIB_SIZE_AT], "little") in _BMP_DIB_SIZES
        if head.startswith(_RIFF):
            return head[_WEBP_AT] == _WEBP
        return head.startswith(_JPEG_TIFF)

    def parse(self, data: bytes, *, filename: str, limits: ParseLimits) -> ParsedDocument:
        """一张图算一页，整页都要 OCR；绕过注册表直接调用时也要核对文件头。"""
        _ = filename, limits
        if not self.matches(data[:HEAD_BYTES]):
            raise ParseError(DocumentErrorCode.UNSUPPORTED_FILE_TYPE, "文件内容不是受支持的图片")
        return ParsedDocument(blocks=(), page_count=1, ocr_pages=(1,))
