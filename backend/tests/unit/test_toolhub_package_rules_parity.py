"""包规则里照抄平台的几处（函数工具的 schema、出网域名、名称），结论要和平台原来的一致。

包规则和仓库共用一份代码，不能 import 应用里别的模块，只好各写一份。平台那边的规则改了，这里会失败，
提醒把包规则一起改。包规则多一条：属性名、enum、default 里不能有不可见字符，这里比对用的值都不含。
"""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from app.iam.schemas import names
from app.toolhub.admin import function_domains, function_schema
from app.toolhub.function_rules import SENSITIVE_KEYWORD
from app.toolhub.packages.rules import domains, portable, text
from app.toolhub.schemas import function_config
from tests.helpers.package_rules import Dice, mutate_value, splice

pytestmark = pytest.mark.unit

INPUT = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "description": "文本", "minLength": 1, "maxLength": 100},
        "count": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3},
        "tags": {"type": "array", "items": {"type": "string", "enum": ["a", "b"]}, "maxItems": 5},
        "options": {
            "type": "object",
            "properties": {"deep": {"type": "object", "properties": {"on": {"type": "boolean"}}}},
            "required": ["deep"],
            "additionalProperties": False,
        },
    },
    "required": ["text"],
    "additionalProperties": False,
}
CONFIG = {
    "type": "object",
    "required": ["api_key"],
    "properties": {
        "api_key": {"type": "string", "title": "密钥", "x-secret": True},
        "region": {"type": "string", "default": "cn"},
        "retries": {"type": "integer", "default": 3, "description": "次数"},
        "debug": {"type": "boolean", "default": False},
    },
}
LABEL = "a" * 63
DOMAINS = (
    *("example.com", "*.example.com", "a.b.example.com", "xn--fiq228c.com", "a--b.com", "1a.com"),
    *("example", "*.com", "*", "*.", "", ".", "example.com.", ".example.com", "a..com", "a.*.com"),
    *("EXAMPLE.com", "例子.com", "a_b.com", "-a.com", "a-.com", " example.com", "example.com\n"),
    *("192.0.2.1", "*.192.0.2.1", "[2001:db8::1]", "2001:db8::1", "example.com:443", "1.2.3"),
    *("example.0x1", "example.1", "0x7f000001", "https://example.com", "example.com/a", "**.a.com"),
    *(f"{LABEL}.com", f"{LABEL}a.com", ".".join([LABEL] * 3 + ["a" * 61]), ".".join([LABEL] * 4)),
    *(f"*.{'.'.join([LABEL] * 3 + ['a' * 61])}", f"*.{'.'.join([LABEL] * 3 + ['a' * 62])}"),
)
CONFIG_NAMES = (
    *("a", "region", "a1_", "a" * 64, "a" * 65, "", "A", "1a", "_a", "a-b", "a/b", "a~b", "字"),
    *("a\n", "path", "home", "lang", "tmpdir", "lc_all", "python", "python_x", "ld_", "ld", "ld_x"),
    *("https_proxy", "http_proxy", "no_proxy", "all_proxy", "omp_num_threads", "glibc_tunables"),
    *("agentpkg", "agentpkg_", "agentpkg_workspace"),
)
NAME_FRAGMENTS = (
    *("\n", "\t", "\x00", "\x7f", "\u200b", "\u202e", "\u2028", "\u2029", "\ue000", "\ufeff"),
    *(" ", "\u3000", "\u00a0", "e\u0301", "é", "\u212b", "（", "ａ", "👍", "👨\u200d👩", "/", "a"),
)


# ---------------------------------------------------------------- 常量


@pytest.mark.parametrize(
    "name",
    [
        "CTX_PARAMETER",
        "SCHEMA_DEPTH_MAX",
        "SCHEMA_PROPERTIES_MAX",
        "PORTABLE_TYPES",
        "FORBIDDEN_KEYWORDS",
        "PORTABLE_KEYWORDS",
        "CONFIG_TYPES",
        "CONFIG_ROOT_KEYWORDS",
        "CONFIG_ITEM_KEYWORDS",
        "RESERVED_ENV_NAMES",
        "RESERVED_ENV_PREFIXES",
    ],
)
def test_schema_constants(name: str) -> None:
    assert getattr(portable, name) == getattr(function_schema, name)


def test_other_constants() -> None:
    assert portable.SENSITIVE_KEYWORD == SENSITIVE_KEYWORD
    assert portable.CONFIG_ITEMS_MAX == function_config.CONFIG_ITEMS_MAX
    assert portable.CONFIG_NAME_PATTERN == function_config.CONFIG_NAME_PATTERN
    assert text.HIDDEN_CATEGORIES == names.FORBIDDEN_CATEGORIES


# ---------------------------------------------------------------- 函数工具的 schema


def _by_platform(**changes: Any) -> set[str]:
    """平台按函数工具的草稿查出来的位置。"""
    draft = {
        "source": "def main():\n    return 1\n",
        "input_schema": {"type": "object", "additionalProperties": False},
        "output_schema": None,
        "config_schema": {"type": "object"},
        "allowed_domains": [],
    }
    _, issues = function_schema.draft_issues(SimpleNamespace(**draft | changes))
    return {issue.path for issue in issues}


def _by_rules(
    check: Callable[[dict[str, Any], str, portable.Report], None], schema: Any, path: str
) -> set[str]:
    found = set()
    check(schema, path, lambda where, _: found.add(where))
    return found


@pytest.mark.parametrize(
    ("name", "check", "schema"),
    [
        ("input_schema", portable.check_input_schema, INPUT),
        ("output_schema", portable.check_output_schema, INPUT),
        ("config_schema", portable.check_config, CONFIG),
    ],
)
def test_schemas(name: str, check: Any, schema: dict[str, Any]) -> None:
    """随便改几处，两边报出来的位置都一样。"""
    assert _by_rules(check, schema, f"/{name}") == _by_platform(**{name: schema}) == set()
    dice = Dice(name)
    reported = set()
    for _ in range(1000):
        changed = mutate_value(schema, dice)
        if dice.below(2):
            changed = mutate_value(changed, dice)
        if not isinstance(changed, dict):
            continue  # 包里由清单的结构校验挡住，平台由请求模型挡住
        found = _by_rules(check, changed, f"/{name}")
        assert found == _by_platform(**{name: changed})
        reported |= found
    assert len(reported) > 40


@pytest.mark.parametrize("count", [50, 51])
def test_property_count(count: int) -> None:
    properties = {f"p{index}": {"type": "string"} for index in range(count)}
    schema = {"type": "object", "properties": properties, "additionalProperties": False}
    found = _by_rules(portable.check_input_schema, schema, "/input_schema")
    assert (
        found == _by_platform(input_schema=schema) == ({"/input_schema"} if count > 50 else set())
    )


def test_reserved_parameter() -> None:
    schema = INPUT | {"properties": {"ctx": {"type": "string"}, "text": {"type": "string"}}}
    found = _by_rules(portable.check_input_schema, schema, "/input_schema")
    assert found == _by_platform(input_schema=schema) == {"/input_schema/properties/ctx"}


@pytest.mark.parametrize("name", CONFIG_NAMES, ids=ascii)
def test_config_names(name: str) -> None:
    schema = {"type": "object", "properties": {name: {"type": "string"}}}
    found = _by_rules(portable.check_config, schema, "/config_schema")
    assert found == _by_platform(config_schema=schema)


# ---------------------------------------------------------------- 域名和名称


def _domain_differs(domain: str) -> bool:
    """包里的域名原样判定，和发布时库里的草稿一样，不先规范化。"""
    refused = domains.domain_problem(domain) is not None
    return refused != (function_domains.domain_problem(domain) is not None)


def test_domains() -> None:
    dice = Dice("domains")
    fragments = (".", "-", "*", "*.", "0", "0x", "a", "A", "例", ":", "[", " ", "\n", "xn--", LABEL)
    changed = [splice(dice.pick(DOMAINS), fragments, dice) for _ in range(2000)]
    assert [domain for domain in (*DOMAINS, *changed) if _domain_differs(domain)] == []
    assert domains.domain_problem("*.example.com") is None


def _kept_by_platform(name: str) -> bool:
    try:
        return names.normalize_name(name) == name
    except ValueError:
        return False


def test_names() -> None:
    """平台存名字前先规范化；包的内容不能改，所以只收规范化后不变的。"""
    dice = Dice("names")
    changed = [splice("抖音 作品发布", NAME_FRAGMENTS, dice) for _ in range(500)]
    kept = [name for name in changed if text.name_problem(name) is None]
    assert kept == [name for name in changed if _kept_by_platform(name)]
    assert 50 < len(kept) < 450
