"""解析插件协议与注册表（docs/design/knowledge-v1.md 第 4.2 节）。

插件是同步的纯函数：输入字节，输出块结构，不碰数据库、密钥和网络；只在 worker 里跑。
按扩展名选插件，再用文件开头的魔数核对，不一致就是 UNSUPPORTED_FILE_TYPE。
内置插件在 plugins/__init__.py 里集中注册，导入本包时自动完成。
"""

from __future__ import annotations

from typing import Protocol

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.file_types import extension_of
from app.knowledge.ingest.parsing.ir import ParsedDocument
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits

__all__ = [
    "HEAD_BYTES",
    "IMAGE_EXTENSIONS",
    "ParserPlugin",
    "ParserRegistry",
    "default_registry",
    "extension_of",
    "is_image",
    "plugin_for",
    "register",
    "resolve_plugin",
    "supported_extensions",
]

HEAD_BYTES = 8192  # 交给 matches 的文件开头字节数
IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}
)


class ParserPlugin(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def extensions(self) -> frozenset[str]:
        """小写，带点，如 ".docx"。"""
        ...

    def matches(self, head: bytes) -> bool:
        """用文件开头的魔数核对类型。"""
        ...

    def parse(self, data: bytes, *, filename: str, limits: ParseLimits) -> ParsedDocument: ...


def is_image(filename: str) -> bool:
    return extension_of(filename) in IMAGE_EXTENSIONS


class ParserRegistry:
    def __init__(self) -> None:
        self._by_extension: dict[str, ParserPlugin] = {}

    def register(self, plugin: ParserPlugin) -> None:
        """扩展名重复时抛错：后注册的插件不能悄悄顶替前一个。"""
        for extension in plugin.extensions:
            if not extension.startswith(".") or extension != extension.lower():
                raise ValueError(f"扩展名要小写并带点: {extension}")
            if extension in self._by_extension:
                owner = self._by_extension[extension].name
                raise ValueError(f"扩展名 {extension} 已由插件 {owner} 注册")
        for extension in plugin.extensions:
            self._by_extension[extension] = plugin

    def plugin_for(self, filename: str) -> ParserPlugin:
        plugin = self._by_extension.get(extension_of(filename))
        if plugin is None:
            raise ParseError(DocumentErrorCode.UNSUPPORTED_FILE_TYPE, "不支持这种文件类型")
        return plugin

    def resolve(self, filename: str, data: bytes) -> ParserPlugin:
        """按扩展名选插件并用魔数核对；扩展名和内容对不上时拒绝。"""
        plugin = self.plugin_for(filename)
        if not plugin.matches(data[:HEAD_BYTES]):
            raise ParseError(DocumentErrorCode.UNSUPPORTED_FILE_TYPE, "文件内容和扩展名不符")
        return plugin

    def supported_extensions(self) -> frozenset[str]:
        return frozenset(self._by_extension)


default_registry = ParserRegistry()


def register(plugin: ParserPlugin) -> None:
    default_registry.register(plugin)


def plugin_for(filename: str) -> ParserPlugin:
    return default_registry.plugin_for(filename)


def resolve_plugin(filename: str, data: bytes) -> ParserPlugin:
    return default_registry.resolve(filename, data)


def supported_extensions() -> frozenset[str]:
    """上传接口据此校验扩展名。"""
    return default_registry.supported_extensions()
