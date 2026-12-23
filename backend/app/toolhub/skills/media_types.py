"""按扩展名定文件类型（docs/design/store-v1.md 10.2、10.5）。

自己列一张表：标准库的 mimetypes 会读系统里的登记，不同的机器结果不一样，也没有 docx、xlsx 这些。
类型只用来显示和下载，下载一律按附件给，内容和扩展名对不上也没有影响。
"""

from __future__ import annotations

import posixpath
from collections.abc import Mapping
from types import MappingProxyType

__all__ = ["UNKNOWN_TYPE", "media_type"]

UNKNOWN_TYPE = "application/octet-stream"
_OFFICE = "application/vnd.openxmlformats-officedocument"
_OPEN_DOCUMENT = "application/vnd.oasis.opendocument"
_TYPES: Mapping[str, str] = MappingProxyType(
    {
        # 文本
        ".txt": "text/plain",
        ".log": "text/plain",
        ".md": "text/markdown",
        ".csv": "text/csv",
        ".tsv": "text/tab-separated-values",
        ".html": "text/html",
        ".htm": "text/html",
        ".css": "text/css",
        ".js": "text/javascript",
        ".py": "text/x-python",
        ".json": "application/json",
        ".jsonl": "application/jsonl",
        ".xml": "application/xml",
        ".yaml": "application/yaml",
        ".yml": "application/yaml",
        ".toml": "application/toml",
        ".srt": "application/x-subrip",
        ".vtt": "text/vtt",
        # 文档
        ".pdf": "application/pdf",
        ".rtf": "application/rtf",
        ".doc": "application/msword",
        ".xls": "application/vnd.ms-excel",
        ".ppt": "application/vnd.ms-powerpoint",
        ".docx": f"{_OFFICE}.wordprocessingml.document",
        ".xlsx": f"{_OFFICE}.spreadsheetml.sheet",
        ".pptx": f"{_OFFICE}.presentationml.presentation",
        ".odt": f"{_OPEN_DOCUMENT}.text",
        ".ods": f"{_OPEN_DOCUMENT}.spreadsheet",
        ".odp": f"{_OPEN_DOCUMENT}.presentation",
        ".epub": "application/epub+zip",
        # 图片
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".svg": "image/svg+xml",
        ".bmp": "image/bmp",
        ".tif": "image/tiff",
        ".tiff": "image/tiff",
        # 音视频
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".m4a": "audio/mp4",
        ".ogg": "audio/ogg",
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
        ".webm": "video/webm",
        # 压缩包、字体
        ".zip": "application/zip",
        ".tar": "application/x-tar",
        ".gz": "application/gzip",
        ".tgz": "application/gzip",
        ".ttf": "font/ttf",
        ".otf": "font/otf",
        ".woff2": "font/woff2",
    }
)


def media_type(path: str) -> str:
    return _TYPES.get(posixpath.splitext(path)[1].lower(), UNKNOWN_TYPE)
