"""接口侧的扩展名表要和解析注册表一致；接口进程不能因此加载解析插件。"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import app
from app.knowledge import file_types
from app.knowledge.ingest.parsing import registry, supported_extensions

pytestmark = pytest.mark.unit

APP_ROOT = Path(app.__file__).parent
HEAVY_MODULES = frozenset({"pypdfium2", "docx", "openpyxl", "pptx", "bs4", "markdown_it", "lxml"})


def module_file(name: str) -> Path | None:
    parts = name.split(".")[1:]
    base = APP_ROOT.joinpath(*parts)
    for candidate in (base / "__init__.py", base.with_suffix(".py")):
        if candidate.is_file():
            return candidate
    return None


def imported_names(path: Path) -> set[str]:
    """一个文件的绝对导入；from x import y 时 y 可能是子模块，两种都算上。"""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def import_closure(start: str) -> tuple[set[str], set[str]]:
    """从 start 出发、沿 app 内部的导入走一遍：(经过的 app 模块, 直接导入的第三方顶层包)。"""
    seen: set[str] = set()
    third_party: set[str] = set()
    pending = [start]
    while pending:
        name = pending.pop()
        path = module_file(name)
        if name in seen or path is None:
            continue
        seen.add(name)
        parents = [".".join(name.split(".")[:i]) for i in range(2, name.count(".") + 1)]
        pending.extend(parents)
        for imported in imported_names(path):
            if imported.startswith("app."):
                pending.append(imported)
            else:
                third_party.add(imported.split(".")[0])
    return seen, third_party


def test_upload_extensions_match_the_parser_registry() -> None:
    assert supported_extensions() == file_types.UPLOAD_EXTENSIONS


def test_extension_of_is_shared() -> None:
    assert registry.extension_of is file_types.extension_of
    assert file_types.extension_of(" 手册.PDF ") == ".pdf"
    assert file_types.extension_of("README") == ""


def test_document_service_does_not_reach_parser_plugins() -> None:
    modules, third_party = import_closure("app.knowledge.documents_service")
    assert "app.knowledge.file_types" in modules  # 走查本身是通的
    assert not {m for m in modules if m.startswith("app.knowledge.ingest")}
    assert not third_party & HEAVY_MODULES
