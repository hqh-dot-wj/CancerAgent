"""代码形状检查的自写规则：循环嵌套、循环里逐条 I/O、查询函数写副作用、体量、魔法数字。

只做纯分析（输入源码文本，输出违规列表），不读写文件；由 check_code_shape.py 调用。
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass

LOOP_MAX_DEPTH = 2
FILE_MAX_LINES = 500
FUNC_MAX_LINES = 60
ALLOWED_NUMBERS = frozenset({0, 1, -1, 2})

QUERY_NAME = re.compile(
    r"^_*(get|list|find|fetch|load|select|is|has|count|check|query|search|exists)_"
)
IO_RECEIVER = re.compile(
    r"^(self\.)?_*(store|session|db_session|repo|repository|cache|client|redis|storage)$"
)
RECEIVER_WRITE_ATTRS = frozenset(
    {
        "add",
        "add_all",
        "delete",
        "merge",
        "set",
        "setex",
        "hset",
        "xadd",
        "expire",
        "incr",
        "incrby",
        "lpush",
        "rpush",
        "zadd",
        "put_object",
        "put_bytes",
    }
)
ALWAYS_WRITE_ATTRS = frozenset({"commit", "flush"})
SQL_WRITE_BUILDERS = frozenset({"insert", "update", "delete"})

FUNC_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

Span = tuple[int, int, str]


@dataclass(frozen=True, slots=True)
class Violation:
    path: str
    line: int
    rule: str
    scope: str
    message: str

    @property
    def key(self) -> str:
        return f"{self.rule}@{self.scope}"


# ---------------------------------------------------------------- 作用域定位


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"
    return "?"


def collect_scopes(tree: ast.Module) -> list[Span]:
    spans: list[Span] = []

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, SCOPE_NODES):
                name = f"{prefix}{child.name}"
                spans.append((child.lineno, child.end_lineno or child.lineno, name))
                walk(child, f"{name}.")
            else:
                walk(child, prefix)

    walk(tree, "")
    return spans


def scope_at(spans: list[Span], line: int) -> str:
    inside = [s for s in spans if s[0] <= line <= s[1]]
    if not inside:
        return "<module>"
    return max(inside, key=lambda s: s[0])[2]


# ---------------------------------------------------------------- 魔法数字的豁免位置


def numeric_value(node: ast.AST) -> int | float | None:
    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        return value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = numeric_value(node.operand)
        return -inner if inner is not None else None
    return None


def exempt_subtree(node: ast.AST | None, exempt: set[int]) -> None:
    if node is not None:
        exempt.update(id(sub) for sub in ast.walk(node))


def is_constant_name(target: ast.AST) -> bool:
    return isinstance(target, ast.Name) and target.id.isupper()


def exempt_for_function(node: ast.FunctionDef | ast.AsyncFunctionDef, exempt: set[int]) -> None:
    # 参数默认值、装饰器参数、类型注解里的数字有名字或不是逻辑，不算魔法值
    for default in [*node.args.defaults, *node.args.kw_defaults, *node.decorator_list]:
        exempt_subtree(default, exempt)
    for arg in [*node.args.args, *node.args.kwonlyargs, *node.args.posonlyargs]:
        exempt_subtree(arg.annotation, exempt)
    exempt_subtree(node.returns, exempt)


def exempt_for_assign(node: ast.Assign | ast.AnnAssign, exempt: set[int]) -> None:
    # `batch_size = 64` 与 `MAX_RETRY = 3` 都已经给数字起了名字
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    if isinstance(node, ast.AnnAssign):
        exempt_subtree(node.annotation, exempt)
    named_literal = node.value is not None and numeric_value(node.value) is not None
    if named_literal or all(is_constant_name(t) for t in targets):
        exempt_subtree(node.value, exempt)


def exempt_for_compare(node: ast.Compare, exempt: set[int]) -> None:
    # 比较里的魔法值交给 ruff PLR2004，这里不重复报
    for operand in [node.left, *node.comparators]:
        if numeric_value(operand) is not None:
            exempt_subtree(operand, exempt)


def collect_number_exemptions(tree: ast.Module) -> set[int]:
    exempt: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, FUNC_NODES):
            exempt_for_function(node, exempt)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            exempt_for_assign(node, exempt)
        elif isinstance(node, ast.Compare):
            exempt_for_compare(node, exempt)
    return exempt


# ---------------------------------------------------------------- 写副作用识别


def write_call_label(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return f"{func.id}()" if func.id in SQL_WRITE_BUILDERS else None
    if not isinstance(func, ast.Attribute):
        return None
    receiver = dotted(func.value)
    if func.attr in ALWAYS_WRITE_ATTRS:
        return f"{receiver}.{func.attr}()"
    if func.attr in RECEIVER_WRITE_ATTRS and IO_RECEIVER.match(receiver):
        return f"{receiver}.{func.attr}()"
    return None


def walk_own_body(node: ast.AST) -> Iterator[ast.AST]:
    """遍历函数自身的语句，不进入嵌套的函数、类和 lambda。"""
    for child in ast.iter_child_nodes(node):
        yield child
        if not isinstance(child, (*SCOPE_NODES, ast.Lambda)):
            yield from walk_own_body(child)


# ---------------------------------------------------------------- 访问器


class ShapeVisitor(ast.NodeVisitor):
    def __init__(self, rel: str, tree: ast.Module) -> None:
        self.rel = rel
        self.spans = collect_scopes(tree)
        self.exempt = collect_number_exemptions(tree)
        self.found: list[Violation] = []
        self.loop_depth = 0
        self.func_depth = 0

    def add(self, node: ast.AST, rule: str, message: str) -> None:
        line = getattr(node, "lineno", 1)
        self.found.append(Violation(self.rel, line, rule, scope_at(self.spans, line), message))

    # --- 函数：长度、查询函数写副作用；循环层数按函数重新计数
    def visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        length = (node.end_lineno or node.lineno) - node.lineno + 1
        if length > FUNC_MAX_LINES:
            self.add(
                node, "func-lines", f"函数 {node.name} 共 {length} 行（上限 {FUNC_MAX_LINES}）"
            )
        if QUERY_NAME.match(node.name):
            self.check_query_writes(node)
        saved_depth, self.loop_depth = self.loop_depth, 0
        self.func_depth += 1
        self.generic_visit(node)
        self.func_depth -= 1
        self.loop_depth = saved_depth

    visit_FunctionDef = visit_function
    visit_AsyncFunctionDef = visit_function

    def check_query_writes(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for sub in walk_own_body(node):
            label = write_call_label(sub) if isinstance(sub, ast.Call) else None
            if label is not None:
                message = f"查询函数 {node.name} 里调用了 {label}，查询不应有写副作用"
                self.add(sub, "query-writes", message)
                return

    # --- 循环与推导式的嵌套层数
    def enter_loops(self, node: ast.AST, levels: int) -> None:
        before = self.loop_depth
        self.loop_depth += levels
        if before <= LOOP_MAX_DEPTH < self.loop_depth:
            self.add(node, "loop-depth", f"循环嵌套 {self.loop_depth} 层（上限 {LOOP_MAX_DEPTH}）")
        self.generic_visit(node)
        self.loop_depth = before

    def visit_loop(self, node: ast.For | ast.AsyncFor | ast.While) -> None:
        self.enter_loops(node, 1)

    visit_For = visit_loop
    visit_AsyncFor = visit_loop
    visit_While = visit_loop

    def visit_comprehension_node(self, node: ast.AST) -> None:
        self.enter_loops(node, len(getattr(node, "generators", ())))

    visit_ListComp = visit_comprehension_node
    visit_SetComp = visit_comprehension_node
    visit_DictComp = visit_comprehension_node
    visit_GeneratorExp = visit_comprehension_node

    # --- 循环里逐条 await I/O
    def visit_Await(self, node: ast.Await) -> None:
        call = node.value
        if self.loop_depth and isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
            receiver = dotted(call.func.value)
            if IO_RECEIVER.match(receiver):
                message = f"循环里逐条 await {receiver}.{call.func.attr}()，应改成批量"
                self.add(node, "await-in-loop", message)
        self.generic_visit(node)

    # --- 魔法数字（函数体内、未命名的数字字面量）
    def visit_UnaryOp(self, node: ast.UnaryOp) -> None:
        if numeric_value(node) is None:
            self.generic_visit(node)
            return
        self.check_number(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        self.check_number(node)

    def check_number(self, node: ast.AST) -> None:
        value = numeric_value(node)
        if value is None or not self.func_depth or id(node) in self.exempt:
            return
        if value not in ALLOWED_NUMBERS:
            self.add(node, "magic-number", f"数字字面量 {value!r} 要提成具名常量")


def check_source(rel: str, text: str) -> list[Violation]:
    """对一份源码跑全部自写规则；语法错误的文件交给 ruff 报，这里跳过。"""
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError:
        return []
    visitor = ShapeVisitor(rel, tree)
    visitor.visit(tree)
    line_count = len(text.splitlines())
    if line_count > FILE_MAX_LINES:
        message = f"文件共 {line_count} 行（上限 {FILE_MAX_LINES}），应按职责拆分"
        visitor.found.append(Violation(rel, 1, "file-lines", "<file>", message))
    return visitor.found
