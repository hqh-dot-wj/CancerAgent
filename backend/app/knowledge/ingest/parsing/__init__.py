"""文档解析：块结构、插件注册表、限制、解析计划；导入本包即注册全部内置插件。"""

from app.knowledge.ingest.parsing import plugins as _plugins
from app.knowledge.ingest.parsing.ir import (
    Block,
    BlockKind,
    ParsedDocument,
    dump_blocks,
    load_blocks,
    render_markdown,
)
from app.knowledge.ingest.parsing.limits import ParseError, ParseLimits, TextBudget
from app.knowledge.ingest.parsing.planner import ParseDecision, decide
from app.knowledge.ingest.parsing.registry import (
    ParserPlugin,
    extension_of,
    is_image,
    plugin_for,
    resolve_plugin,
    supported_extensions,
)

BUILTIN_PLUGINS = _plugins  # 引用一下：导入即注册，不是无用导入

__all__ = [
    "BUILTIN_PLUGINS",
    "Block",
    "BlockKind",
    "ParseDecision",
    "ParseError",
    "ParseLimits",
    "ParsedDocument",
    "ParserPlugin",
    "TextBudget",
    "decide",
    "dump_blocks",
    "extension_of",
    "is_image",
    "load_blocks",
    "plugin_for",
    "render_markdown",
    "resolve_plugin",
    "supported_extensions",
]
