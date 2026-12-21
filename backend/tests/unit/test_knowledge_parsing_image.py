"""K1 解析：图片插件。"""

from __future__ import annotations

import pytest

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import ParseError, ParseLimits
from app.knowledge.ingest.parsing.plugins.image import ImagePlugin
from tests.helpers.knowledge_parsing_samples import BMP, JPEG, PNG, TIFF_BE, TIFF_LE, WEBP

pytestmark = pytest.mark.unit


SAMPLES = {"png": PNG, "jpeg": JPEG, "bmp": BMP, "tif": TIFF_LE, "tif-be": TIFF_BE, "webp": WEBP}


@pytest.mark.parametrize("data", list(SAMPLES.values()), ids=list(SAMPLES))
def test_image_goes_to_ocr_as_one_page(data: bytes) -> None:
    plugin = ImagePlugin()
    assert plugin.matches(data)
    doc = plugin.parse(data, filename="scan.png", limits=ParseLimits())
    assert doc.blocks == ()
    assert doc.page_count == 1
    assert doc.ocr_pages == (1,)


@pytest.mark.parametrize(
    "data",
    [
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIDAT",  # 签名后第一个块不是 IHDR
        b"BMW quarterly report text",  # 只有「BM」两个字节对得上
        b"RIFF\x00\x00\x00\x00WAVEfmt ",  # RIFF 但不是 WEBP
        b"GIF89a",
        b"",
    ],
)
def test_image_rejects_wrong_headers(data: bytes) -> None:
    plugin = ImagePlugin()
    assert not plugin.matches(data)
    with pytest.raises(ParseError) as error:
        plugin.parse(data, filename="scan.png", limits=ParseLimits())
    assert error.value.code is DocumentErrorCode.UNSUPPORTED_FILE_TYPE
