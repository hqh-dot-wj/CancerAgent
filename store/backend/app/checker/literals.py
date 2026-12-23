"""代码规则里和字符串字面量有关的部分（docs/design/store-v1.md 4.6 第 3 项）。

- 没声明的域名：网址里的主机，以及整串就是主机名的字符串；
- 很长的 base64、十六进制字面量，长得像随机数的串，大段的二进制字节；
- /etc、/proc 和用户目录下的路径。
"""

from __future__ import annotations

import ast
import math
import re
from collections import Counter
from collections.abc import Collection, Iterator

from app.checker.domains import bare_host, is_declared, url_hosts
from app.checker.python_rules import Hit, merged

_BASE64 = re.compile(r"[A-Za-z0-9+/_-]{200,}={0,2}")
_HEX = re.compile(r"[0-9A-Fa-f]{128,}")
_TOKEN = re.compile(r"[A-Za-z0-9+/=_-]{40,}")
_ENTROPY_MIN = 4.5
_DISTINCT_MIN = 8
_BINARY_MIN_BYTES = 64
_TEXT_BYTES = frozenset(range(32, 127)) | frozenset(b"\t\n\r")
_SENSITIVE_PATH = re.compile(r"(?:file://)?(?:/(?:etc|proc|root|home|Users)(?:/|$)|~/)")
# 写进说明的部分：到第一个不像文件名的字符为止，最多几级；很长的一段可能是令牌，也到那里为止
_PATH_SHOWN = re.compile(r"(?:file://)?~?(?:/(?:[\w.-]{1,32}(?![\w.-]))?){1,6}")


def _is_mixed(token: str) -> bool:
    """大小写字母和数字都有。普通的单词表、下划线命名不会同时有。"""
    tests = (str.isupper, str.islower, str.isdigit)
    return all(any(test(char) for char in token) for test in tests)


def _entropy(token: str) -> float:
    counts = Counter(token).values()
    return -sum(count / len(token) * math.log2(count / len(token)) for count in counts)


def _encoded_problem(text: str) -> str | None:
    compact = "".join(text.split())
    if _HEX.fullmatch(compact) and len(set(compact)) >= _DISTINCT_MIN:
        return f"很长的十六进制字面量（{len(compact)} 个字符）"
    if _BASE64.fullmatch(compact) and _is_mixed(compact):
        return f"很长的 base64 字面量（{len(compact)} 个字符）"
    if any(_is_mixed(token) and _entropy(token) >= _ENTROPY_MIN for token in _TOKEN.findall(text)):
        return "字符串里有一段像随机数或者编码过的内容"
    return None


def _binary_problem(data: bytes) -> str | None:
    odd = sum(byte not in _TEXT_BYTES for byte in data)
    if len(data) >= _BINARY_MIN_BYTES and odd * 2 > len(data):
        return f"大段的二进制字节（{len(data)} 字节）"
    return None


def _shown_path(text: str) -> str:
    found = _PATH_SHOWN.match(text)
    shown = found[0] if found is not None else ""
    return shown if shown == text else f"{shown}…"


def _string_hits(text: str, line: int, network: Collection[str]) -> Iterator[Hit]:
    problem = _encoded_problem(text)
    if problem is not None:
        yield Hit("encoded-literal", problem, line)
    if _SENSITIVE_PATH.match(text):
        yield Hit("sensitive-path", f"读写敏感位置：{_shown_path(text)}", line)
    whole = bare_host(text)
    hosts = [(whole, 0)] if whole is not None else url_hosts(text)
    for host, position in hosts:
        if not is_declared(host, network):
            message = f"{host} 不在清单的 permissions.network 里"
            yield Hit("undeclared-domain", message, line + text.count("\n", 0, position))


def _constant_hits(node: ast.Constant, network: Collection[str]) -> Iterator[Hit]:
    value = node.value
    if isinstance(value, bytes):
        problem = _binary_problem(value)
        if problem is not None:
            yield Hit("encoded-literal", problem, node.lineno)
            return
        # b"https://…"、b"aGVs…" 也按文字查
        value = value.decode("latin-1")
    if isinstance(value, str):
        yield from _string_hits(value, node.lineno, network)


def literal_hits(tree: ast.AST, network: Collection[str]) -> list[Hit]:
    """说明写得一样的合成一条。"""
    lines: dict[tuple[str, str], set[int]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant):
            continue
        for hit in _constant_hits(node, network):
            lines.setdefault((hit.rule, hit.message), set()).add(hit.line)
    return [merged(rule, message, found) for (rule, message), found in lines.items()]
