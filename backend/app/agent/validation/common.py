"""取值校验共用的小工具（docs/design/agent-v1.md 第 3.1、25.4 节）：收集问题和几条通用规则。

values.py 和各节点自己的校验文件（tools.py、http.py、human_input.py、flow_values.py）共用。
字符串的必填按去掉首尾空白后是否为空判断；FIELD_REQUIRED、FIELD_INVALID 不带参数。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from app.agent.dsl.conditions import Condition, const_matches, takes_right
from app.agent.dsl.types import NAME_RE, ConstValue, Ref, ValueOrRef, VarType
from app.agent.validation.report import Issue, IssueCode, IssueParam, make_issue

__all__ = [
    "FieldLike",
    "Found",
    "blank",
    "check_fields",
    "check_names",
    "condition_values",
    "require_items",
    "require_text",
    "require_value",
]


@dataclass(slots=True)
class Found:
    """一个节点（node_id 为 None 时是整张图）上的问题。"""

    node_id: str | None
    issues: list[Issue] = field(default_factory=list)

    def report(self, code: IssueCode, path: str, **params: IssueParam) -> None:
        self.issues.append(make_issue(code, node_id=self.node_id, path=path, params=params))


def blank(text: str | None) -> bool:
    return text is None or not text.strip()


def require_text(found: Found, path: str, text: str | None) -> None:
    if blank(text):
        found.report(IssueCode.FIELD_REQUIRED, path)


def require_items(found: Found, path: str, items: Sequence[object]) -> None:
    """列表至少要有一项。问题分类的类别数（至少 2 个）在结构校验的第 1 步查。"""
    if not items:
        found.report(IssueCode.FIELD_REQUIRED, path)


def require_value(found: Found, path: str, value: ValueOrRef | None) -> None:
    """常量或引用；常量 null 也算没填，要清空请用对应的运算。"""
    if value is None or (isinstance(value, ConstValue) and value.value is None):
        found.report(IssueCode.FIELD_REQUIRED, path)


def check_names(
    found: Found, base: str, names: Sequence[str], reserved: frozenset[str] = frozenset()
) -> None:
    """用户输入的名字：必填、格式（NAME_RE，fullmatch）、保留名、重复的报在后出现的那个上。"""
    seen: set[str] = set()
    for index, name in enumerate(names):
        path = f"{base}/{index}/name"
        if not name:
            found.report(IssueCode.FIELD_REQUIRED, path)
        elif NAME_RE.fullmatch(name) is None:
            found.report(IssueCode.FIELD_INVALID, path)
        elif name in reserved:
            found.report(IssueCode.HANDLE_RESERVED, path, name=name)
        elif name in seen:
            found.report(IssueCode.NAME_DUPLICATE, path, name=name)
        seen.add(name)


def condition_values(found: Found, path: str, condition: Condition) -> None:
    """每行要有左边和运算符；有右边的运算符要填右边，一元运算符不能带右边（第 2.7 节）。

    条件分支的各个条件和循环的结束条件共用。
    """
    require_items(found, f"{path}/items", condition.items)
    for index, item in enumerate(condition.items):
        base = f"{path}/items/{index}"
        if item.left is None:
            found.report(IssueCode.FIELD_REQUIRED, f"{base}/left")
        if item.op is None:
            found.report(IssueCode.FIELD_REQUIRED, f"{base}/op")
        elif takes_right(item.op):
            require_value(found, f"{base}/right", item.right)
        elif item.right is not None:
            found.report(IssueCode.FIELD_INVALID, f"{base}/right")


class FieldLike(Protocol):
    """字段声明的样子：FieldDecl，以及默认值可以是引用的人工输入字段（HumanInputField）。"""

    @property
    def name(self) -> str: ...

    @property
    def type(self) -> VarType: ...

    @property
    def options(self) -> Sequence[str]: ...

    @property
    def max_length(self) -> int | None: ...

    @property
    def default(self) -> ConstValue | Ref | None: ...


def check_fields(
    found: Found,
    base: str,
    fields: Sequence[FieldLike],
    *,
    allowed: frozenset[VarType],
    reserved: frozenset[str],
) -> None:
    """字段声明（第 3.1 节）：名字，各处限定的类型，options、max_length 只用于 string。

    默认值是常量时要符合类型、长度和可选值；是引用时类型由引用校验（refs.py）查。
    """
    check_names(found, base, [item.name for item in fields], reserved)
    for index, decl in enumerate(fields):
        path = f"{base}/{index}"
        is_string = decl.type == VarType.STRING
        if decl.type not in allowed:
            found.report(IssueCode.FIELD_INVALID, f"{path}/type")
        if decl.options and not is_string:
            found.report(IssueCode.FIELD_INVALID, f"{path}/options")
        if decl.max_length is not None and (not is_string or decl.max_length < 1):
            found.report(IssueCode.FIELD_INVALID, f"{path}/max_length")
        default = decl.default
        if isinstance(default, ConstValue) and not _default_fits(decl, default):
            found.report(IssueCode.FIELD_INVALID, f"{path}/default")


def _default_fits(decl: FieldLike, default: ConstValue) -> bool:
    value = default.value
    if not const_matches(value, decl.type):
        return False
    if not isinstance(value, str):
        return True
    short_enough = decl.max_length is None or len(value) <= decl.max_length
    return short_enough and (not decl.options or value in decl.options)
