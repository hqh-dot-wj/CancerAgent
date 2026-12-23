"""SKILL.md 的 frontmatter 和正文（docs/design/store-v1.md 3.4）。"""

from __future__ import annotations

import pytest

from app.packages import rules
from app.packages.rules import limits
from tests.support.rule_issues import Found, shown

pytestmark = pytest.mark.unit

PATH = "skills/demo/SKILL.md"
INVALID = [("SKILL_INVALID", PATH)]
HEAD = "name: demo\ndescription: 演示用\n"


def _inspect(content: str | bytes) -> tuple[rules.SkillDocument | None, Found]:
    raw = content.encode() if isinstance(content, str) else content
    document, issues = rules.inspect_skill_md(raw, directory="demo", path=PATH)
    assert (document is None) == bool(issues)
    return document, shown(issues)


def _issues(header: str) -> Found:
    """只给 frontmatter 里面的内容。"""
    return _inspect(f"---\n{header}---\n正文\n")[1]


# ---------------------------------------------------------------- 读出来的内容


def test_document() -> None:
    header = (
        "name: demo\n"
        "description: >-\n  第一行\n  接着\n"
        "license: Apache-2.0\n"
        "compatibility: 需要网络\n"
        "metadata:\n  author: example\n  revision: '3'\n"
        "allowed-tools: Read Write\n"
    )
    document, issues = _inspect(f"---\n{header}---\n# 用法\n\n---\n结尾没有换行")
    assert issues == []
    assert document == rules.SkillDocument(
        name="demo",
        description="第一行 接着",
        body="# 用法\n\n---\n结尾没有换行",
        license="Apache-2.0",
        compatibility="需要网络",
        metadata={"author": "example", "revision": "3"},
        allowed_tools="Read Write",
    )


def test_optional_keys_are_empty_by_default() -> None:
    document, _ = _inspect(f"---\n{HEAD}---")
    assert document is not None
    assert (document.license, document.compatibility, document.allowed_tools) == (None, None, None)
    assert (document.metadata, document.body) == ({}, "")


def test_windows_line_breaks() -> None:
    document, issues = _inspect(f"---\n{HEAD}---\n正文\n".replace("\n", "\r\n"))
    assert issues == []
    assert document is not None
    assert document.body == "正文\r\n"


# ---------------------------------------------------------------- 分隔行


@pytest.mark.parametrize(
    ("content", "ok"),
    [
        (f"---\n{HEAD}---\n", True),
        (f"--- \t\n{HEAD}---  \n正文", True),
        (f"---\n# 注释\n\n{HEAD}\n---\n", True),
        ("", False),
        ("---", False),
        ("---\n---\n", False),
        (f"\n---\n{HEAD}---\n", False),
        (f"\ufeff---\n{HEAD}---\n", False),
        (f"----\n{HEAD}----\n", False),
        (f"---\n{HEAD} ---\n", False),
        (f"---\n{HEAD}...\n", False),
        (f"---\n{HEAD}--- text\n", False),
        (f"---\r{HEAD}---\r", False),
        (f"---\n{HEAD}\u2028---\u2028name: other\n---\n", False),
        (f"---\n{HEAD}...\n---\n", True),
        (f"---\n%YAML 1.1\n{HEAD}---\n", False),
    ],
    ids=lambda value: ascii(value)[:48],
)
def test_fences(content: str, ok: bool) -> None:
    assert _inspect(content)[1] == ([] if ok else INVALID)


@pytest.mark.parametrize("raw", [b"\xff", b"---\nname: demo\x00\n---\n"])
def test_not_text(raw: bytes) -> None:
    assert _inspect(raw)[1] == [("PACKAGE_TEXT_NOT_UTF8", PATH)]


# ---------------------------------------------------------------- 各项的上限


def _padded(size: int) -> str:
    """frontmatter 正好这么多字节，用注释补足。"""
    return HEAD + "#" + "a" * (size - len(HEAD.encode()) - 2) + "\n"


@pytest.mark.parametrize("over", [0, 1])
def test_frontmatter_size(over: int) -> None:
    header = _padded(limits.FRONTMATTER_MAX_BYTES + over)
    assert len(header.encode()) == limits.FRONTMATTER_MAX_BYTES + over
    assert _issues(header) == (INVALID if over else [])


@pytest.mark.parametrize("over", [0, 1])
def test_file_size(over: int) -> None:
    content = f"---\n{HEAD}---\n".encode().ljust(limits.SKILL_MD_MAX_BYTES + over)
    assert _inspect(content)[1] == ([("PACKAGE_TOO_LARGE", PATH)] if over else [])


@pytest.mark.parametrize(("key", "limit"), [("description", 1024), ("compatibility", 500)])
def test_text_length(key: str, limit: int) -> None:
    """按字符数算，不按字节。"""
    for length, expected in ((limit, []), (limit + 1, INVALID)):
        fields = {"name": "demo", "description": "x"} | {key: "字" * length}
        assert _issues("".join(f"{name}: {text}\n" for name, text in fields.items())) == expected


def test_metadata_count() -> None:
    items = [f"  k{index}: v\n" for index in range(21)]
    assert _issues(f"{HEAD}metadata:\n{''.join(items[:20])}") == []
    assert _issues(f"{HEAD}metadata:\n{''.join(items)}") == INVALID


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("a", True),
        ("a1-b2", True),
        ("a" * 64, True),
        ("a" * 65, False),
        ("-a", False),
        ("a-", False),
        ("a--b", False),
        ("A", False),
        ("a_b", False),
        ("技能", False),
        ("a.b", False),
    ],
)
def test_name(name: str, ok: bool) -> None:
    raw = f"---\nname: {name}\ndescription: x\n---\n".encode()
    _, issues = rules.inspect_skill_md(raw, directory=name, path=PATH)
    assert shown(issues) == ([] if ok else INVALID)
    _, issues = rules.inspect_skill_md(raw, directory=f"{name}x", path=PATH)
    assert ("SKILL_INVALID", PATH) in shown(issues)


# ---------------------------------------------------------------- 取值


@pytest.mark.parametrize(
    "header",
    [
        "",
        "text\n",
        "- a\n",
        "1\n",
        "name: demo\n",
        "description: x\n",
        "name:\ndescription: x\n",
        "name: 1\ndescription: x\n",
        "name: demo\ndescription:\n",
        "name: demo\ndescription: ''\n",
        "name: demo\ndescription: '  '\n",
        "name: demo\ndescription: [x]\n",
        "name: demo\ndescription: yes\n",
        "name: demo\ndescription: 2024-01-01\n",
        'name: demo\ndescription: "a\\u200bb"\n',
        'name: demo\ndescription: "a\\u202eb"\n',
        'name: demo\ndescription: "a\\0b"\n',
        'name: demo\ndescription: "a\\ud800b"\n',
        'name: "demo\\n"\ndescription: x\n',
        f"{HEAD}license: 1.0\n",
        f"{HEAD}license: ''\n",
        f"{HEAD}compatibility: null\n",
        f"{HEAD}allowed-tools: [Read, Write]\n",
        f"{HEAD}metadata: text\n",
        f"{HEAD}metadata: [a]\n",
        f"{HEAD}metadata:\n",
        f"{HEAD}metadata: {{a: 1}}\n",
        f"{HEAD}metadata: {{1: a}}\n",
        f"{HEAD}metadata: {{a: null}}\n",
        f"{HEAD}metadata: {{a: {{b: c}}}}\n",
        f'{HEAD}metadata: {{a: "x\\u200by"}}\n',
        f"{HEAD}Name: x\n",
        f"{HEAD}version: 1.0\n",
        f"{HEAD}1: x\n",
        f"{HEAD}null: x\n",
        f"{HEAD}hooks: {{}}\n",
    ],
    ids=ascii,
)
def test_invalid_values(header: str) -> None:
    assert set(_issues(header)) == set(INVALID)


def test_line_breaks_are_allowed_in_text() -> None:
    assert _issues("name: demo\ndescription: |\n  第一行\n  \t第二行\n") == []


def test_every_problem_is_reported() -> None:
    raw = b"---\nname: other\nversion: 1\nauthor: x\nlicense: 1\nmetadata: {a: 1, 2: b}\n---\n"
    _, issues = rules.inspect_skill_md(raw, directory="demo", path=PATH)
    # version、author 不认识；缺 description；license 不是字符串；名字对不上；metadata 两项不对
    assert len(issues) == 7
    assert len({issue.message for issue in issues}) == 7


# ---------------------------------------------------------------- YAML 里不收的写法


@pytest.mark.parametrize(
    "header",
    [
        "name: &n demo\ndescription: x\n",
        "name: demo\ndescription: *n\n",
        "&a name: demo\ndescription: x\n",
        "&a {name: demo, description: x}\n",
        f"{HEAD}metadata: &m {{a: b}}\n",
        f"{HEAD}name: demo\n",
        f'{HEAD}"name": demo\n',
        f"{HEAD}metadata: {{a: b, a: c}}\n",
        f"<<: {{license: MIT}}\n{HEAD}",
        f"{HEAD}metadata: {{<<: {{a: b}}}}\n",
        "name: !!str demo\ndescription: x\n",
        "name: demo\ndescription: !!python/name:os.system x\n",
        "!!map {name: demo, description: x}\n",
        f"{HEAD}? {{a: b}}\n: c\n",
        f"{HEAD}? [a]\n: c\n",
        f"{HEAD}metadata: {{a: [[[b]]]}}\n",
        f"{HEAD}  bad: indent\n",
        "name: demo\ndescription: 'open\n",
        "name: demo\n\tdescription: x\n",
        "name: demo\ndescription: @x\n",
        "name: demo\ndescription: a: b\n",
    ],
    ids=ascii,
)
def test_refused_yaml(header: str) -> None:
    assert _issues(header) == INVALID


@pytest.mark.parametrize("char", ["\r", "\x85", "\u2028", "\u2029", "\u200b", "\u202e"], ids=ascii)
def test_hidden_characters_in_the_source(char: str) -> None:
    """前四个 YAML 都当换行：看原文的人看不出后面多了一个键。"""
    assert _issues(f"name: demo\ndescription: x{char}license: MIT\n") == INVALID
    assert _issues(f"{HEAD}# 注释{char}x\n") == INVALID


@pytest.mark.parametrize(
    "value",
    [
        "2024-13-45",
        "2001-12-14t21:59:43.10-99:99",
        "0x_",
        "0b_",
        "1" * 5000,
        "1" + ":1" * 5000,
        "1" + ":1" * 5000 + ".0",
        '"\\UFFFFFFFF"',
        "[" * 8000,
        "{a: " * 4000,
        "=",
    ],
    ids=lambda value: value[:16],
)
def test_values_that_break_the_yaml_library(value: str) -> None:
    """这些取值会让 PyYAML 抛 ValueError、OverflowError 之类的异常。"""
    assert _issues(f"name: demo\ndescription: {value}\n") == INVALID
