"""别名与函数名的生成（docs/design/toolhub-v1.md 第 7.2 节）。

- 别名：工具名里的 ASCII 字母和数字，小写，_ 连接，截到 16 位，去掉末尾的 _，以字母开头；
  取不出来（中文名、只有数字）时 tool1、tool2……；占用了加序号；
- 操作部分：非 [A-Za-z0-9_] 换成 _，合并连续的 _，去掉首尾的 _，为空时 op；
- 拼接后超过 64 位截断操作部分；冲突时截到 57 位接 _ 和 SHA-256(binding_id + "\\n" + 操作名)
  的 6 位十六进制，还撞上时取后面的 6 位；同样的输入总得到同样的名字。
"""

from __future__ import annotations

import hashlib
import re

import pytest

from app.toolhub.admin.function_names import (
    alias_from_tool_name,
    assign_function_names,
    base_function_name,
    operation_part,
    suffixed_function_name,
    unique_alias,
)
from app.toolhub.tables import ALIAS_PATTERN, FUNCTION_NAME_MAX_LENGTH, FUNCTION_NAME_PATTERN

pytestmark = pytest.mark.unit

BINDING_ID = "bind_0193f3b8c0d07a1b9c2d3e4f5a6b7c8d"
ALIAS_RULE = re.compile(ALIAS_PATTERN)
FUNCTION_RULE = re.compile(FUNCTION_NAME_PATTERN)


def _digest(binding_id: str, operation: str) -> str:
    return hashlib.sha256(f"{binding_id}\n{operation}".encode()).hexdigest()


@pytest.mark.parametrize(
    ("tool_name", "alias"),
    [
        ("CRM", "crm"),
        ("Jira Cloud", "jira_cloud"),
        ("GitHub 工具 v2", "github_v2"),
        ("飞书-Docs", "docs"),
        ("123 Weather", "weather"),
        ("2fa-helper", "fa_helper"),
        ("A Very Long Tool Name Here", "a_very_long_tool"),
        ("abcdefghijklmno pq", "abcdefghijklmno"),
    ],
)
def test_alias_from_tool_name(tool_name: str, alias: str) -> None:
    assert alias_from_tool_name(tool_name) == alias
    assert ALIAS_RULE.fullmatch(alias)


@pytest.mark.parametrize("tool_name", ["客户管理", "123", "—— · ——", "_"])
def test_alias_from_tool_name_needs_a_letter(tool_name: str) -> None:
    assert alias_from_tool_name(tool_name) is None


def test_unique_alias_numbers_from_tool_one() -> None:
    assert unique_alias(None, set()) == "tool1"
    assert unique_alias(None, {"tool1", "tool3"}) == "tool2"


def test_unique_alias_appends_the_smallest_free_number() -> None:
    assert unique_alias("crm", set()) == "crm"
    assert unique_alias("crm", {"crm"}) == "crm2"
    assert unique_alias("crm", {"crm", "crm2"}) == "crm3"


def test_unique_alias_stays_within_sixteen_characters() -> None:
    base = "a" * 16
    assert unique_alias(base, {base}) == "a" * 15 + "2"
    # 截短后末尾是 _ 的去掉，别名不以 _ 结尾
    edge = "abcdefghijklmn_p"
    assert unique_alias(edge, {edge}) == "abcdefghijklmn2"
    for alias in (unique_alias(base, {base}), unique_alias(edge, {edge})):
        assert ALIAS_RULE.fullmatch(alias)


@pytest.mark.parametrize(
    ("operation", "part"),
    [
        ("get_user", "get_user"),
        ("get.user", "get_user"),
        ("a..b--c", "a_b_c"),
        ("__x__", "x"),
        ("1st-call", "1st_call"),
        ("...", "op"),
        ("-", "op"),
    ],
)
def test_operation_part(operation: str, part: str) -> None:
    assert operation_part(operation) == part


def test_base_function_name_joins_alias_and_operation() -> None:
    assert base_function_name("crm", "get.user") == "crm__get_user"
    # 操作名以数字开头也合法：函数名以别名开头
    assert base_function_name("crm", "1st-call") == "crm__1st_call"


def test_long_function_names_cut_the_operation_part() -> None:
    operation = "x" * 128
    name = base_function_name("crm", operation)
    assert name == "crm__" + "x" * (FUNCTION_NAME_MAX_LENGTH - len("crm__"))
    assert len(name) == FUNCTION_NAME_MAX_LENGTH
    # 截断处是 _ 的去掉：别名 16 位 + "__" + 45 个 y 正好 63 位，第 64 位是 _
    cut = base_function_name("abcdefghijklmnop", "y" * 45 + "_z" * 10)
    assert cut == "abcdefghijklmnop__" + "y" * 45


def test_conflicts_get_a_hash_suffix() -> None:
    names = assign_function_names("crm", BINDING_ID, ["a.b", "a_b"], set())
    assert names["a.b"] == "crm__a_b"
    assert names["a_b"] == f"crm__a_b_{_digest(BINDING_ID, 'a_b')[:6]}"


def test_conflicts_with_existing_names_of_the_agent() -> None:
    names = assign_function_names("crm", BINDING_ID, ["search"], {"crm__search"})
    assert names == {"search": f"crm__search_{_digest(BINDING_ID, 'search')[:6]}"}


def test_long_conflicting_names_replace_the_last_seven_characters() -> None:
    operation = "x" * 128
    base = base_function_name("crm", operation)
    names = assign_function_names("crm", BINDING_ID, [operation], {base})
    suffixed = names[operation]
    assert len(suffixed) == FUNCTION_NAME_MAX_LENGTH
    assert suffixed == base[:-7] + "_" + _digest(BINDING_ID, operation)[:6]


def test_conflicting_suffix_moves_to_the_next_window() -> None:
    first = suffixed_function_name("crm__search", BINDING_ID, "search")
    names = assign_function_names("crm", BINDING_ID, ["search"], {"crm__search", first})
    assert names["search"] == f"crm__search_{_digest(BINDING_ID, 'search')[6:12]}"


def test_names_are_stable_and_valid() -> None:
    operations = ["get.user", "get_user", "list-users", "1st", "x" * 128, "..."]
    first = assign_function_names("crm", BINDING_ID, operations, set())
    again = assign_function_names("crm", BINDING_ID, operations, set())
    assert first == again
    assert len(set(first.values())) == len(operations)
    for name in first.values():
        assert FUNCTION_RULE.fullmatch(name), name


def test_suffix_depends_on_the_binding() -> None:
    other = assign_function_names("crm", "bind_other", ["search"], {"crm__search"})
    mine = assign_function_names("crm", BINDING_ID, ["search"], {"crm__search"})
    assert other != mine
