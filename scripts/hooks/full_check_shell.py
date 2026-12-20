"""把一条 shell 命令切成片段和参数，供 full_check_rules.py 识别全量检查。

只做纯文本处理：去掉 here-doc 正文，引号外的换行当作 ;，按 ; && || | 和括号切片段，
去掉重定向和外层引号；另有拆选项的小工具。认不出的写法宁可放过，不报错。
"""

from __future__ import annotations

import re
import shlex

PREFIX_COMMANDS = frozenset({"time", "env", "nice", "nohup", "exec", "command", "builtin"})
TIMEOUT_VALUE_OPTIONS = frozenset({"-s", "--signal", "-k", "--kill-after"})
MODULE_OPTIONS = frozenset({"-m", "--module"})

EXECUTABLE_SUFFIX = re.compile(r"\.(exe|cmd|bat)$")
PATH_SEPARATORS = re.compile(r"[\\/]")
ENV_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_]\w*)\1")
HERESTRING_OPEN = ("@'", '@"')
HERESTRING_CLOSE = frozenset({"'@", '"@'})
SEPARATOR = re.compile(r"[;&|()]+")
REDIRECT = re.compile(r"[&<>]*[<>][&<>]*")
FD_NUMBER = re.compile(r"\d+")
QUOTES = "'\""
QUOTED_MIN_LENGTH = 2

Options = dict[str, list[str]]


def segments(command: str) -> list[list[str]]:
    """按 ; && || | 和括号切成片段，去掉引号、重定向和 here-doc 正文。"""
    parts: list[list[str]] = [[]]
    skip_next = False
    for token in _tokens(_join_lines(_strip_heredocs(command))):
        if skip_next:
            skip_next = False
        elif SEPARATOR.fullmatch(token):
            parts.append([])
        elif REDIRECT.fullmatch(token):
            skip_next = True
            _drop_fd(parts[-1])
        else:
            parts[-1].append(_unquote(token))
    return [part for part in parts if part]


def program(token: str) -> str:
    """命令名：去掉目录和 .exe / .cmd / .bat，转小写。"""
    name = PATH_SEPARATORS.split(token)[-1].lower()
    return EXECUTABLE_SUFFIX.sub("", name)


def without_prefixes(tokens: list[str]) -> list[str]:
    """去掉打头的环境变量赋值和 time、env、timeout 这类包装命令。"""
    index = 0
    while index < len(tokens):
        name = program(tokens[index])
        if ENV_ASSIGNMENT.fullmatch(tokens[index]) or name in PREFIX_COMMANDS:
            index += 1
        elif name == "timeout":
            index = _after_timeout(tokens, index + 1)
        else:
            break
    return tokens[index:]


def split_options(args: list[str], valued: frozenset[str]) -> tuple[Options, list[str]]:
    """拆成选项（名 → 值列表，开关的值是空串）和位置参数；valued 里的选项带一个值。"""
    options: Options = {}
    positionals: list[str] = []
    index = 0
    while index < len(args):
        name, value, index = _option_at(args, index, valued)
        if name is None:
            positionals.append(value)
        else:
            options.setdefault(name, []).append(value)
    return options, positionals


def leading_options(args: list[str], valued: frozenset[str]) -> tuple[Options, list[str]]:
    """只拆打头的选项：遇到第一个非选项、或取到 -m / --module 的值就停，其余原样返回。"""
    options: Options = {}
    index = 0
    while index < len(args):
        name, value, after = _option_at(args, index, valued)
        if name is None:
            break
        options.setdefault(name, []).append(value)
        index = after
        if name in MODULE_OPTIONS:
            break
    return options, args[index:]


def last_value(options: Options, names: frozenset[str]) -> str | None:
    values = [value for name in sorted(names) for value in options.get(name, [])]
    return values[-1] if values else None


def _option_at(args: list[str], index: int, valued: frozenset[str]) -> tuple[str | None, str, int]:
    """args[index] 处的一个参数：（选项名，位置参数时为 None；值或参数本身；下一个参数的位置）。"""
    word = args[index]
    if not word.startswith("-") or word == "-":
        return None, word, index + 1
    name, has_value, value = word.partition("=")
    if has_value or name not in valued:
        return name, value, index + 1
    following = args[index + 1] if index + 1 < len(args) else ""
    return name, following, index + 2


def _strip_heredocs(command: str) -> str:
    """去掉 here-doc（<<EOF … EOF）和 PowerShell here-string（@' … '@）的正文：那是数据。"""
    kept: list[str] = []
    end: str | None = None
    for line in command.splitlines():
        if end is not None:
            closing = line.strip() == end or (
                end in HERESTRING_CLOSE and line.lstrip().startswith(end)
            )
            end = None if closing else end
            continue
        kept.append(line)
        end = _heredoc_end(line)
    return "\n".join(kept)


def _heredoc_end(line: str) -> str | None:
    match = HEREDOC.search(line)
    if match:
        return match.group(2)
    stripped = line.rstrip()
    return stripped[-1] + "@" if stripped.endswith(HERESTRING_OPEN) else None


def _join_lines(command: str) -> str:
    """引号外的换行当作 ;：多行命令里每一行是独立的片段。"""
    chars: list[str] = []
    quote = ""
    for char in command:
        if quote:
            quote = "" if char == quote else quote
        elif char in QUOTES:
            quote = char
        chars.append(";" if char == "\n" and not quote else char)
    return "".join(chars)


def _tokens(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=False, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:  # 引号不配对：识别不了就不拦
        return []


def _drop_fd(part: list[str]) -> None:
    """2>&1 里的 2 属于重定向，不是参数。"""
    if part and FD_NUMBER.fullmatch(part[-1]):
        part.pop()


def _unquote(token: str) -> str:
    quoted = len(token) >= QUOTED_MIN_LENGTH and token[0] == token[-1] and token[0] in QUOTES
    return token[1:-1] if quoted else token


def _after_timeout(tokens: list[str], start: int) -> int:
    index = start
    while index < len(tokens) and tokens[index].startswith("-"):
        index += 2 if tokens[index] in TIMEOUT_VALUE_OPTIONS else 1
    return index + 1  # 跳过时长
