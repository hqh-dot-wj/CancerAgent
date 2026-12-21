"""上传接口用的文件类型表：不 import 解析插件。

解析插件在导入时就拉起 pypdfium2、python-docx、openpyxl、lxml 等重库（约 0.7 秒、
几十 MB 内存）；接口进程只需要判断扩展名，所以单独放一张表。和解析注册表是否一致，
由 tests/unit/test_knowledge_file_types.py 检查：加插件时两边一起改。
"""

from __future__ import annotations

import os

__all__ = ["UPLOAD_EXTENSIONS", "extension_of"]

UPLOAD_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".txt",
        ".csv",
        ".tsv",
        ".md",
        ".markdown",
        ".htm",
        ".html",
        ".docx",
        ".xlsx",
        ".pptx",
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".bmp",
        ".tif",
        ".tiff",
        ".webp",
    }
)


def extension_of(filename: str) -> str:
    """小写、带点的扩展名；没有扩展名时为空串。"""
    return os.path.splitext(filename.strip().lower())[1]
