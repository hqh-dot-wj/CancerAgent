"""一个 Python 文件里，名字和属性可能指向哪些模块、函数（docs/design/store-v1.md 4.6 的代码检查）。

只看语法，不导入也不执行。认得这些写法：

- import a.b as c、from a import b as c、from a import *；
- importlib.import_module("os")、__import__("os") 的结果，参数是写死的字符串时；
- getattr(os, "system")，属性名是写死的字符串时；
- builtins.eval 和 eval 算同一个；
- 看不出类型的对象，只认事先列好的几个方法名，如事件循环的 subprocess_exec。

不分作用域和先后：一个名字在文件里导入过几次，每个指向都算，它本来的意思也算。所以
from re import compile 以后的 compile，仍然可能是内置的那个。宁可多提醒，不能因为别处有个重名的就
漏掉。

看不出来的：把模块赋给别的变量再用，从 sys.modules、__dict__ 或者别的模块的属性里取（shutil.os），
拼出来的名字。这些靠人工审核和沙箱。
"""

from __future__ import annotations

import ast
from collections.abc import Collection, Iterable, Iterator, Mapping

_IMPORT_CALLS = frozenset({"__import__", "importlib.import_module", "importlib.__import__"})
_GETATTR = "getattr"
_BUILTINS = "builtins"


class Catalog:
    """关心的模块和函数。别的指向一出现就丢掉，所以一个名字的指向再多，也不会拖慢检查。

    modules 是整个模块，它的任何成员都记成这个模块。methods 是看不出对象类型、只按成员名认的：
    成员名 → 记成什么名字。
    """

    def __init__(
        self, names: Iterable[str], modules: Collection[str], methods: Mapping[str, str]
    ) -> None:
        self._modules = frozenset(modules)
        self.methods = methods
        paths = [
            name.split(".") for name in (*names, *modules, *_IMPORT_CALLS, _GETATTR, _BUILTINS)
        ]
        # 半路经过的也要认得：os.path.expanduser 经过 os 和 os.path
        self._known = frozenset(
            ".".join(path[:size]) for path in paths for size in range(1, len(path) + 1)
        )

    def roots(self) -> list[str]:
        return [name for name in self._known if "." not in name]

    def member(self, owner: str, name: str) -> str | None:
        """owner.name 的全名，不关心的为空。"""
        full = name if owner == _BUILTINS else f"{owner}.{name}"
        if full in self._known:
            return full
        return owner if owner in self._modules else None

    def members(self, module: str) -> list[str]:
        """from module import * 会带进来的全名。"""
        return [name for name in self._known if name.rpartition(".")[0] == module]

    def locate(self, name: str) -> str | None:
        """导入语句里写的全名。相对导入的以点开头，是包里自己的模块，不会和标准库混。"""
        first, *rest = name.split(".")
        found = first if first in self._known else None
        for part in rest:
            if found is None:
                return None
            found = self.member(found, part)
        return found


def _imported(node: ast.Import | ast.ImportFrom) -> Iterator[tuple[str, str | None]]:
    """(全名, 在文件里叫什么)。import a.b 绑定的是 a，就是它本来的意思，第二项为空。"""
    if isinstance(node, ast.Import):
        yield from ((item.name, item.asname) for item in node.names)
        return
    module = "." * node.level + (node.module or "")
    yield from ((f"{module}.{item.name}", item.asname or item.name) for item in node.names)


class _Names:
    """aliases 是名字 → 可能的指向；targets 是已经算过的表达式 → 可能的指向。"""

    def __init__(self, catalog: Catalog) -> None:
        self._catalog = catalog
        self._aliases = {name: {name} for name in catalog.roots()}
        self._targets: dict[ast.expr, set[str]] = {}

    def bind(self, name: str, alias: str) -> None:
        if alias == "*":
            for member in self._catalog.members(name.removesuffix(".*")):
                self._aliases.setdefault(member.rpartition(".")[2], set()).add(member)
            return
        found = self._catalog.locate(name)
        if found is not None:
            self._aliases.setdefault(alias, set()).add(found)

    def evaluate(self, node: ast.Name | ast.Attribute | ast.Call) -> set[str]:
        """里面的表达式要先算过。"""
        if isinstance(node, ast.Name):
            # 给变量起名叫 compile 不算用了 compile
            found = self._aliases.get(node.id, set()) if isinstance(node.ctx, ast.Load) else set()
        elif isinstance(node, ast.Attribute):
            found = self._attribute(node.value, node.attr)
        else:
            found = self._result(node)
        if found:
            self._targets[node] = found
        return found

    def _attribute(self, owner: ast.expr, name: str) -> set[str]:
        owners = self._targets.get(owner, set())
        found = {self._catalog.member(target, name) for target in owners}
        found.add(self._catalog.methods.get(name))
        return {item for item in found if item is not None}

    def _result(self, call: ast.Call) -> set[str]:
        """import_module("os") → os，getattr(os, "system") → os.system。"""
        called = self._targets.get(call.func, set())
        match call.args:
            case [ast.Constant(value=str(name)), *_] if called & _IMPORT_CALLS:
                # __import__("os.path") 给的是 os，import_module("os.path") 给的是 os.path
                found = {self._catalog.locate(name), self._catalog.locate(name.partition(".")[0])}
                return {item for item in found if item is not None}
            case [owner, ast.Constant(value=str(name)), *_] if _GETATTR in called:
                return self._attribute(owner, name)
        return set()


def references(tree: ast.AST, catalog: Catalog) -> Iterator[tuple[str, int]]:
    """文件里导入和用到的全名，连同行号。一处可能指向几个，都列出来。"""
    nodes = list(ast.walk(tree))
    names = _Names(catalog)
    for node in nodes:
        if isinstance(node, ast.Import | ast.ImportFrom):
            for name, alias in _imported(node):
                if alias is not None:
                    names.bind(name, alias)
                found = catalog.locate(name)
                if found is not None:
                    yield found, node.lineno
    # ast.walk 由外到里，倒过来就是由里到外：每个表达式只算一次，写得再长、套得再深也不会反复算
    for node in reversed(nodes):
        if isinstance(node, ast.Name | ast.Attribute | ast.Call):
            for target in names.evaluate(node):
                yield target, node.lineno
