"""代码规则里和调用有关的部分（docs/design/store-v1.md 4.6 第 3 项）。

按全名判断，出现就算，不管是不是在调用：run = os.system 这样先赋值再用的也查得到。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

from app.checker.names import Catalog, references

_EXEC_FORMS = ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")
_OS_PROCESS = (
    *("system", "popen", "fork", "forkpty", "posix_spawn", "posix_spawnp", "startfile"),
    *(f"exec{form}" for form in _EXEC_FORMS),
    *(f"spawn{form}" for form in _EXEC_FORMS),
)
# 事件循环对象的方法。对象是什么类型看不出来，所以不管在什么对象上，叫这个名字就算
_LOOP_METHODS = {name: f"loop.{name}" for name in ("subprocess_exec", "subprocess_shell")}


@dataclass(frozen=True, slots=True)
class CallRule:
    """modules 是整个模块，用到它的任何成员都合成一条；names 是单个的全名。

    message 里的 {} 填命中的那个。
    """

    rule: str
    message: str
    modules: tuple[str, ...] = ()
    names: tuple[str, ...] = ()


PROCESS_RULE = CallRule(
    "undeclared-subprocess",
    "清单没有声明 permissions.subprocess，却用了 {}",
    modules=(
        *("subprocess", "pty", "multiprocessing", "ctypes", "cffi"),
        *("_posixsubprocess", "_multiprocessing", "_ctypes", "_cffi_backend"),
        *("asyncio.subprocess", "concurrent.futures.process"),
    ),
    names=(
        *(f"os.{name}" for name in _OS_PROCESS),
        *(f"posix.{name}" for name in _OS_PROCESS),
        *("asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell"),
        *_LOOP_METHODS.values(),
        "concurrent.futures.ProcessPoolExecutor",
    ),
)
WARNING_RULES = (
    CallRule("dynamic-code", "用 {} 动态执行代码", names=("eval", "exec", "compile")),
    CallRule(
        "dynamic-import",
        "用 {} 动态导入",
        modules=("importlib.util", "importlib.machinery", "runpy", "imp"),
        names=("__import__", "importlib.import_module", "importlib.__import__"),
    ),
    CallRule(
        "raw-socket",
        "用 {} 直接建网络连接",
        modules=("_socket",),
        names=(
            *("socket.socket", "socket.create_connection", "socket.create_server"),
            *("socket.fromfd", "asyncio.open_connection", "asyncio.start_server"),
        ),
    ),
    CallRule(
        "home-directory",
        "用 {} 找用户目录",
        names=("os.path.expanduser", "pathlib.Path.home"),
    ),
)
CALL_RULES = (PROCESS_RULE, *WARNING_RULES)
_CATALOG = Catalog(
    [name for rule in CALL_RULES for name in rule.names],
    [name for rule in CALL_RULES for name in rule.modules],
    _LOOP_METHODS,
)


@dataclass(frozen=True, slots=True)
class Hit:
    rule: str
    message: str
    line: int


def merged(rule: str, message: str, lines: set[int]) -> Hit:
    """同样的问题合成一条，位置是第一处，后面写上一共几行。"""
    count = f"，共 {len(lines)} 行" if len(lines) > 1 else ""
    return Hit(rule, message + count, min(lines))


def call_hits(tree: ast.AST, *, subprocess_declared: bool) -> list[Hit]:
    """同一条规则、同一个名字合成一条。"""
    rules = WARNING_RULES if subprocess_declared else CALL_RULES
    lines: dict[str, set[int]] = {}
    for name, line in references(tree, _CATALOG):
        lines.setdefault(name, set()).add(line)
    hits = [
        merged(rule.rule, rule.message.format(name), lines[name])
        for name in sorted(lines)
        for rule in rules
        if name in rule.names or name in rule.modules
    ]
    return sorted(hits, key=lambda hit: hit.line)
