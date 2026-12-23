"""清单里单个字段的规则（docs/design/store-v1.md 3.2）。合规时返回空，否则返回给人看的说明。

传进来的值已经过了结构校验：类型对，长度在上限以内。
"""

from __future__ import annotations

from urllib.parse import urlsplit

from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name

from .text import hidden_problem

NAMESPACE_MAX = 100
NAME_MAX = 64
_PLAIN = "首尾不能有空白，只能用 ASCII 字符"


def id_problem(value: str) -> str | None:
    namespace, _, name = value.partition("/")
    if len(namespace) > NAMESPACE_MAX or len(name) > NAME_MAX:
        return f"命名空间最多 {NAMESPACE_MAX} 个字符，名称最多 {NAME_MAX} 个"
    return None


def license_problem(value: str) -> str | None:
    if not _is_plain(value):
        return _PLAIN
    try:
        canonicalize_license_expression(value)
    except InvalidLicenseExpression:
        return "不是 SPDX 许可证表达式，如 Apache-2.0、MIT OR Apache-2.0"
    return None


def platform_problem(value: str) -> str | None:
    if not _is_plain(value):
        return _PLAIN
    try:
        found = len(SpecifierSet(value))
    except InvalidSpecifier:
        found = 0
    return None if found else "不是 PEP 440 的版本范围，如 >=1.0,<2"


def homepage_problem(value: str) -> str | None:
    problem = hidden_problem(value)
    if problem is not None:
        return problem
    try:
        parts = urlsplit(value)
        usable = bool(parts.hostname) and parts.port != 0
    except ValueError:
        usable = False
    if not usable:
        return "不是合法的地址"
    return "地址里不能带用户名和密码" if "@" in parts.netloc else None


def requirement_problem(value: str) -> str | None:
    if not _is_plain(value):
        return _PLAIN
    if "@" in value or ";" in value:
        return "不能带 URL 和环境标记"
    try:
        Requirement(value)
    except InvalidRequirement:
        return "不是 PEP 508 的写法，如 httpx>=0.27"
    return None


def distribution_name(requirement: str) -> str:
    """依赖的发行版名，规范化以后的：大小写和 - _ . 的写法不同也算同一个。"""
    return canonicalize_name(Requirement(requirement).name)


def _is_plain(value: str) -> bool:
    return value.isascii() and value.isprintable() and value == value.strip()
