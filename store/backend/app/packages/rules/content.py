"""单个文件的类型和内容（docs/design/store-v1.md 3.5 的「文本文件」「二进制文件」「一律拒绝」）。"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping

from .issues import MANIFEST_PATH, IssueCode
from .limits import (
    FILE_MAX_BYTES,
    ICON_MAX_BYTES,
    MANIFEST_MAX_BYTES,
    README_MAX_BYTES,
    SKILL_MD_MAX_BYTES,
)
from .office import OFFICE_MAIN_TYPES, OfficeRules
from .text import decode_text

README_PATH = "README.md"
ICON_PATH = "icon.png"
SKILLS_DIRECTORY = "skills"
SKILL_MD_NAME = "SKILL.md"

# 设计里列到 .j2 为止，后面是同类的纯文本格式。别的语言的脚本（.sh、.js 等）不收：沙箱只跑 Python
TEXT_EXTENSIONS = frozenset(
    {".md", ".py", ".json", ".yaml", ".yml", ".toml", ".txt", ".csv", ".xml", ".html", ".j2"}
    | {".jinja", ".jinja2", ".tmpl", ".htm", ".css", ".tsv", ".jsonl", ".ini", ".cfg", ".sql"}
    | {".rst", ".pyi", ".typed"}
)
# 没有扩展名、但可以收的文本文件
TEXT_NAMES = frozenset({"LICENSE", "NOTICE"})
_FONT = rb"\x00\x01\x00\x00|OTTO|true"
# 二进制文件：扩展名 → 开头要符合的样子。Office 文件在 office.py 里查
BINARY_SIGNATURES: Mapping[str, re.Pattern[bytes]] = {
    extension: re.compile(pattern, re.DOTALL)
    for extension, pattern in {
        ".png": rb"\x89PNG\r\n\x1a\n",
        ".jpg": rb"\xff\xd8\xff",
        ".jpeg": rb"\xff\xd8\xff",
        ".gif": rb"GIF8[79]a",
        ".webp": rb"RIFF.{4}WEBP",
        ".pdf": rb"%PDF-",
        ".ttf": _FONT,
        ".otf": _FONT,
        ".woff2": rb"wOF2",
    }.items()
}
_IN_ASSETS = re.compile(rf"{SKILLS_DIRECTORY}/[^/]+/assets/")

_FORBIDDEN_NAMES = frozenset({"__pycache__", ".git", ".ds_store"})
# ELF、Mach-O（含通用二进制）、PE。纯文本也可能以 MZ 开头，真正的 PE 文件头里有很多 0
_EXECUTABLE = re.compile(
    rb"\x7fELF|\xfe\xed\xfa[\xce\xcf]|[\xce\xcf]\xfa\xed\xfe"
    rb"|\xca\xfe\xba[\xbe\xbf]|[\xbe\xbf]\xba\xfe\xca|MZ.{0,61}\x00",
    re.DOTALL,
)
# zip、gzip、bzip2、xz、7z、rar、zstd、tar
_ARCHIVE = re.compile(
    rb"PK(?:\x03\x04|\x05\x06|\x07\x08)|\x1f\x8b|BZh[1-9]1AY&SY|\xfd7zXZ\x00"
    rb"|7z\xbc\xaf\x27\x1c|Rar!\x1a\x07|\x28\xb5\x2f\xfd|.{257}ustar",
    re.DOTALL,
)
_ZIP_DIRECTORY = b"PK\x01\x02"
_ZIP_END = b"PK\x05\x06"
_ZIP_TAIL_MAX = 22 + 0xFFFF  # 结束记录加最长的注释

TEXT_MESSAGE = "文本文件要是 UTF-8，不能有 NUL 字符"


def extension_of(path: str) -> str:
    return posixpath.splitext(path)[1].lower()


def is_text(path: str) -> bool:
    return extension_of(path) in TEXT_EXTENSIONS or posixpath.basename(path) in TEXT_NAMES


def is_skill_md(path: str) -> bool:
    """skills/<技能>/SKILL.md；更深的同名文件只是普通的说明。"""
    parent, name = posixpath.split(path)
    return name == SKILL_MD_NAME and posixpath.dirname(parent) == SKILLS_DIRECTORY


def size_limit(path: str) -> int:
    limits = {
        MANIFEST_PATH: MANIFEST_MAX_BYTES,
        README_PATH: README_MAX_BYTES,
        ICON_PATH: ICON_MAX_BYTES,
    }
    return SKILL_MD_MAX_BYTES if is_skill_md(path) else limits.get(path, FILE_MAX_BYTES)


def name_problem(path: str) -> str | None:
    """只看路径就知道不能收的，文件和目录都按它查。"""
    if _FORBIDDEN_NAMES.intersection(path.casefold().split("/")):
        return "不能有 __pycache__、.git 和 .DS_Store"
    return None


def file_problem(path: str, content: bytes, office: OfficeRules) -> tuple[IssueCode, str] | None:
    """src/、skills/ 里的文件，以及根目录的 README、LICENSE。清单和图标另有检查。"""
    problem = name_problem(path) or _place_problem(path)
    problem = problem or _signature_problem(path, content, office)
    if problem is not None:
        return IssueCode.PACKAGE_FILE_TYPE_NOT_ALLOWED, problem
    if is_text(path) and decode_text(content) is None:
        return IssueCode.PACKAGE_TEXT_NOT_UTF8, TEXT_MESSAGE
    return None


def _place_problem(path: str) -> str | None:
    if is_text(path):
        return None
    extension = extension_of(path)
    if extension not in BINARY_SIGNATURES and extension not in OFFICE_MAIN_TYPES:
        return f"不能有 {extension} 文件" if extension else "文件要有扩展名"
    return None if _IN_ASSETS.match(path) else "二进制文件只能放在技能的 assets/ 下"


def _signature_problem(path: str, content: bytes, office: OfficeRules) -> str | None:
    if _EXECUTABLE.match(content):
        return "不能有可执行文件"
    extension = extension_of(path)
    if extension in OFFICE_MAIN_TYPES:
        return office.problem(content, extension)
    if _ARCHIVE.match(content) or ends_with_zip(content):
        return "不能有嵌套的压缩包"
    signature = BINARY_SIGNATURES.get(extension)
    if signature is not None and not signature.match(content):
        return "内容和扩展名不符"
    return None


def ends_with_zip(content: bytes) -> bool:
    """图片、字体后面接着一个 zip：审核时看不出来，Python 却能从里面导入代码。

    Python 从末尾往前找结束记录，不核对注释的长度，所以这里也不核对。
    """
    return content.rfind(_ZIP_END, -_ZIP_TAIL_MAX) >= 0 and _ZIP_DIRECTORY in content
