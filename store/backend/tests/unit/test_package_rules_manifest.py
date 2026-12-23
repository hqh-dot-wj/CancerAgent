"""清单：严格的 JSON、结构和语义规则（docs/design/store-v1.md 3.2–3.4）。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.packages import rules
from tests.support.package_rules import find_case
from tests.support.rule_issues import shown

pytestmark = pytest.mark.unit

FUNCTION: dict[str, Any] = find_case("manifests", "function-l0")["manifest"]
SKILL: dict[str, Any] = find_case("manifests", "skill-l2")["manifest"]
OPERATION: dict[str, Any] = FUNCTION["operations"][0]


def _raw_problems(raw: bytes) -> list[str]:
    """清单里有问题的位置，不带文件名。"""
    facts, issues = rules.inspect_manifest(raw)
    assert (facts is None) == bool(issues)
    found = shown(issues)
    assert {code for code, _ in found} <= {"MANIFEST_INVALID"}
    return [path.removeprefix("manifest.json#") for _, path in found]


def _problems(base: dict[str, Any], **fields: Any) -> list[str]:
    """盖掉清单的几个字段再查，值为 None 是去掉这个字段。"""
    manifest = {name: value for name, value in (base | fields).items() if value is not None}
    return _raw_problems(json.dumps(manifest).encode())


def _operation(**fields: Any) -> dict[str, Any]:
    return OPERATION | fields


def _input(**fields: Any) -> dict[str, Any]:
    """只有一个操作的 operations，盖掉 inputSchema 的几个关键字。"""
    schema = {"type": "object", "additionalProperties": False} | fields
    return {"operations": [_operation(inputSchema=schema)]}


# ---------------------------------------------------------------- JSON


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\xff",
        b"\xef\xbb\xbf{}",
        b"{'a': 1}",
        b'{"a": 1,}',
        b'{"a": 1} {"b": 2}',
        b'{"a": NaN}',
        b'{"a": Infinity}',
        b'{"a": -Infinity}',
        b'{"a": 1e999}',
        b'{"a": -1e999}',
        b'{"a": ' + b"9" * 5000 + b"}",
        b'{"a": "\\u0000"}',
        b'{"\\u0000": 1}',
        b'{"a": "\\ud800"}',
        b'{"a": "\\udc00\\ud800"}',
        b'{"a": {"b": [{"c": 1, "c": 2}]}}',
        b'{"a": "tab\there"}',
        b"null",
        b"[]",
        b"1",
        b'"text"',
        b"[" * 60_000,
        b'{"a":' * 13_000,
    ],
    ids=lambda raw: ascii(raw[:24]),
)
def test_strict_json(raw: bytes) -> None:
    assert _raw_problems(raw) == [""]


def test_json_nesting() -> None:
    """清单本身是第 1 层。字符串里的括号不算。"""

    def nested(depth: int) -> bytes:
        return json.dumps(FUNCTION | {"x": 0}).replace('"x": 0', '"x": ' + _lists(depth)).encode()

    assert _raw_problems(nested(31)) == ["/x"]
    assert _raw_problems(nested(32)) == [""]
    assert _problems(FUNCTION, summary='"\\[{' * 40) == []


def _lists(depth: int) -> str:
    return "[" * depth + "]" * depth


def test_escaped_pairs_and_formatting_are_fine() -> None:
    raw = json.dumps(FUNCTION | {"displayName": "\U0001f600"}, indent=2).encode()
    assert b"\\ud83d\\ude00" in raw
    assert _raw_problems(raw.replace(b"\n", b"\r\n")) == []


def test_manifest_size() -> None:
    raw = json.dumps(FUNCTION).encode()
    assert _raw_problems(raw.ljust(65_536)) == []
    _, issues = rules.inspect_manifest(raw.ljust(65_537))
    assert shown(issues) == [("PACKAGE_TOO_LARGE", "manifest.json")]


# ---------------------------------------------------------------- 结构


@pytest.mark.parametrize("name", [*FUNCTION, "type"])
def test_required_fields(name: str) -> None:
    assert _problems(FUNCTION, **{name: None}) == [f"/{name}"]


@pytest.mark.parametrize("base", [FUNCTION, SKILL])
def test_wrong_types_are_reported_once(base: dict[str, Any]) -> None:
    """类型不对的字段不再查语义，也不影响别的字段。"""
    for name in base:
        for value in (1.5, [1], {"a": 1}, True):
            assert {path.split("/")[1] for path in _problems(base, **{name: value})} == {name}


def test_json_pointer_is_escaped() -> None:
    assert _problems(FUNCTION, **{"a/b~c": 1}) == ["/a~1b~0c"]


def test_type_decides_which_half_is_allowed() -> None:
    assert _problems(FUNCTION, skill=SKILL["skill"]) == ["/skill"]
    assert _problems(SKILL, operations=FUNCTION["operations"]) == ["/operations"]
    assert _problems(FUNCTION, type="skill") == ["/skill", "/operations"]
    # 类型不对时，两边都不算错
    assert _problems(FUNCTION, type="plugin", skill={"name": "text-tools"}) == ["/type"]


@pytest.mark.parametrize(
    ("version", "ok"),
    [
        *[(text, True) for text in ("0.0.0", "1.2.0-rc.1", "1.0.0--", "1.0.0-0a.x-y.0")],
        *[(text, True) for text in (f"1.0.0-{'a' * 58}", "999999999999.0.0")],
        *[(text, False) for text in ("01.0.0", "1.0.0-01", "1.0.0-", "v1.0.0", "1.0.0-a..b")],
        *[(text, False) for text in ("1.0.0+1", "1.0.0\n", " 1.0.0", "１.0.0", "1.0.0-é")],
        *[(text, False) for text in (f"1.0.0-{'a' * 59}", "", "1.0.0-" + "1" * 60_000 + "!")],
    ],
    ids=lambda value: ascii(value)[:24],
)
def test_version(version: str, ok: bool) -> None:
    assert _problems(FUNCTION, version=version) == ([] if ok else ["/version"])


@pytest.mark.parametrize(
    ("package_id", "ok"),
    [
        ("a.b/c", True),
        ("a.b.c.d.e.f.g.h/x", True),
        ("a.b.c.d.e.f.g.h.i/x", False),
        (f"com.{'a' * 63}/x", True),
        (f"com.{'a' * 64}/x", False),
        (f"{'a' * 49}.{'b' * 50}/x", True),  # 命名空间正好 100 个字符
        (f"{'a' * 50}.{'b' * 50}/x", False),
        (f"com.example/{'a' * 64}", True),
        (f"com.example/{'a' * 65}", False),
        ("com.example/a--b", False),
        ("com.example/-a", False),
        ("com.example/a_b", False),
        ("com.-example/a", False),
        ("com..example/a", False),
        ("com.example/a/b", False),
        ("com.example/a\n", False),
        ("com.example", False),
    ],
    ids=lambda value: ascii(value)[:32],
)
def test_package_id(package_id: str, ok: bool) -> None:
    assert _problems(FUNCTION, id=package_id) == ([] if ok else ["/id"])


# ---------------------------------------------------------------- 单个字段


@pytest.mark.parametrize("name", ["displayName", "summary"])
@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("文本工具（beta）", True),
        ("Café", True),
        ("Cafe\u0301", False),
        (" x", False),
        ("x\u3000", False),
        ("a\nb", False),
        ("a\u200bb", False),
        ("a\u202eb", False),
        ("a\ue000b", False),
        *((filler, False) for filler in "\u034f\u115f\u1160\u3164\uffa0"),
        ("文本\u3164工具", False),
        ("", False),
        (" ", False),
    ],
    ids=ascii,
)
def test_names(name: str, value: str, ok: bool) -> None:
    assert _problems(FUNCTION, **{name: value}) == ([] if ok else [f"/{name}"])


@pytest.mark.parametrize(
    ("name", "limit"), [("displayName", 64), ("summary", 200), ("license", 200), ("homepage", 500)]
)
def test_text_length(name: str, limit: int) -> None:
    """按字符数算，不按字节。"""
    head, char = {
        "license": ("LicenseRef-", "a"),
        "homepage": ("https://example.com/", "字"),
    }.get(name, ("", "字"))
    text = head + char * (limit - len(head))
    assert _problems(FUNCTION, **{name: text}) == []
    assert _problems(FUNCTION, **{name: text + char}) == [f"/{name}"]


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("MIT", True),
        ("mit", True),
        ("MIT OR Apache-2.0", True),
        ("(MIT AND BSD-3-Clause) OR GPL-2.0-only WITH Classpath-exception-2.0", True),
        ("LicenseRef-Internal", True),
        ("Proprietary", False),
        ("MIT OR", False),
        ("MIT Apache-2.0", False),
        ("MIT/Apache-2.0", False),
        ("MIT\nOR\nApache-2.0", False),
        (" MIT", False),
        ("(" * 200, False),
        ("NONE", False),
        ("许可证", False),
    ],
)
def test_license(value: str, ok: bool) -> None:
    assert _problems(FUNCTION, license=value) == ([] if ok else ["/license"])


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        (">=1.0,<2", True),
        (">= 1.0, < 2", True),
        ("~=1.4", True),
        ("==1.*", True),
        ("!=1.5", True),
        ("*", False),
        ("1.0", False),
        ("^1.0", False),
        (">=1.0 <2", False),
        (",", False),
        (" >=1.0", False),
        (">=1.0\n", False),
        (">=１.0", False),
    ],
)
def test_platform(value: str, ok: bool) -> None:
    assert _problems(FUNCTION, platform=value) == ([] if ok else ["/platform"])


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("https://example.com", True),
        ("https://example.com:8443/a?b=c#d", True),
        ("https://例子.测试/路径", True),
        ("http://example.com", False),
        ("https://", False),
        ("https:///path", False),
        ("https://user:pass@example.com", False),
        ("https://user@example.com", False),
        ("https://example.com:99999", False),
        ("https://example.com:0", False),
        ("https://[::1", False),
        ("https://example.com/a b", False),
        ("https://example.com/\u202egnp", False),
        ("https://example.com\n", False),
        ("HTTPS://example.com", False),
        ("javascript:alert(1)", False),
    ],
)
def test_homepage(value: str, ok: bool) -> None:
    assert _problems(FUNCTION, homepage=value) == ([] if ok else ["/homepage"])


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("httpx", True),
        ("httpx>=0.27", True),
        ("httpx >=0.27, <1", True),
        ("httpx[http2]>=0.27", True),
        ("httpx>=0.27; python_version > '3'", False),
        ("httpx @ https://example.com/httpx.whl", False),
        ("https://example.com/httpx.whl", False),
        ("./httpx", False),
        ("-r requirements.txt", False),
        ("httpx=0.27", False),
        ("httpx >", False),
        ("httpx\n", False),
        (" httpx", False),
        ("", False),
    ],
)
def test_requirement(value: str, ok: bool) -> None:
    runtime = {"base": "python-3.13", "requires": ["PyYAML", value]}
    assert _problems(FUNCTION, runtime=runtime) == ([] if ok else ["/runtime/requires/1"])


def test_same_distribution_twice() -> None:
    """大小写、连字符、下划线和点的写法不同，也是同一个发行版。"""
    requires = ["Foo-Bar>=1", "foo_bar<2", "foo.bar", "foo"]
    problems = _problems(FUNCTION, runtime={"base": "python-3.13", "requires": requires})
    assert problems == ["/runtime/requires/1", "/runtime/requires/2"]


def test_identical_requirements_break_the_structure() -> None:
    """一模一样的两项由结构规则报在数组上，不再逐项查。"""
    runtime = {"base": "python-3.13", "requires": ["httpx", "httpx", "bad @ x"]}
    assert _problems(FUNCTION, runtime=runtime) == ["/runtime/requires"]


@pytest.mark.parametrize("base", ["python-3.12", "python-3.13\n", "", None, 1])
def test_runtime_base(base: Any) -> None:
    assert _problems(FUNCTION, runtime={"base": base}) == ["/runtime/base"]


# ---------------------------------------------------------------- 权限


@pytest.mark.parametrize(
    ("domain", "ok"),
    [
        ("example.com", True),
        ("*.example.com", True),
        ("xn--fsqu00a.xn--0zwm56d", True),
        ("example", False),
        ("*.com", False),
        ("*", False),
        ("*.*.example.com", False),
        ("Example.com", False),
        ("example.com.", False),
        ("例子.测试", False),
        ("example.com:443", False),
        ("https://example.com", False),
        ("192.0.2.1", False),
        ("[2001:db8::1]", False),
        ("2001:db8::1", False),
        ("example.123", False),
        ("example.0x7f", False),
        ("a-.example.com", False),
        (f"{'a' * 63}.example.com", True),
        (f"{'a' * 64}.example.com", False),
        ("example.com\n", False),
    ],
)
def test_network(domain: str, ok: bool) -> None:
    permissions = {"network": ["api.example.com", domain]}
    assert _problems(FUNCTION, permissions=permissions) == (
        [] if ok else ["/permissions/network/1"]
    )


@pytest.mark.parametrize(
    ("limits", "problems"),
    [
        ({"timeoutSeconds": 1, "memoryMb": 256}, []),
        ({"timeoutSeconds": 300, "memoryMb": 1024}, []),
        ({"timeoutSeconds": 0}, ["/timeoutSeconds"]),
        ({"timeoutSeconds": 301}, ["/timeoutSeconds"]),
        ({"timeoutSeconds": 1.5}, ["/timeoutSeconds"]),
        ({"timeoutSeconds": True}, ["/timeoutSeconds"]),
        ({"timeoutSeconds": "30"}, ["/timeoutSeconds"]),
        ({"memoryMb": 257}, ["/memoryMb"]),
        ({"memoryMb": 2048, "cpu": 1}, ["/cpu", "/memoryMb"]),
    ],
)
def test_limits(limits: dict[str, Any], problems: list[str]) -> None:
    found = _problems(FUNCTION, permissions={"limits": limits})
    assert sorted(found) == [f"/permissions/limits{path}" for path in problems]


# ---------------------------------------------------------------- 数组的上限


def test_array_limits() -> None:
    operations = [_operation(name=f"n{index}") for index in range(21)]
    scripts = [{"name": f"n{index}", "path": f"scripts/n{index}.py"} for index in range(21)]
    domains = [f"n{index}.example.com" for index in range(21)]
    requires = [f"n{index}" for index in range(21)]

    def problems(count: int) -> list[str]:
        function = _problems(
            FUNCTION,
            operations=operations[:count],
            permissions={"network": domains[:count]},
            runtime={"base": "python-3.13", "requires": requires[:count]},
        )
        skill = {"name": "douyin-publisher", "scripts": scripts[:count]}
        return sorted([*function, *_problems(SKILL, skill=skill)])

    assert problems(20) == []
    expected = ["/operations", "/permissions/network", "/runtime/requires", "/skill/scripts"]
    assert problems(21) == expected
    assert _problems(FUNCTION, operations=[]) == ["/operations"]


# ---------------------------------------------------------------- 操作和脚本


@pytest.mark.parametrize(
    ("entry", "ok"),
    [
        ("main:run", True),
        ("a.b_c.D1:_run", True),
        ("main", False),
        ("main:", False),
        (":run", False),
        ("a..b:run", False),
        ("a/b:run", False),
        ("../main:run", False),
        ("1a:run", False),
        ("main:a.b", False),
        ("main:run()", False),
        ("主:run", False),
        ("main:run\n", False),
        (f"{'a' * 196}:run", True),
        (f"{'a' * 197}:run", False),
    ],
    ids=lambda value: ascii(value)[:24],
)
def test_entry(entry: str, ok: bool) -> None:
    problems = _problems(FUNCTION, operations=[_operation(entry=entry)])
    assert problems == ([] if ok else ["/operations/0/entry"])


@pytest.mark.parametrize(
    ("name", "ok"),
    [("a", True), ("a" * 64, True), ("a" * 65, False), ("A", False), ("a-b", False), ("1a", False)],
)
def test_action_names(name: str, ok: bool) -> None:
    script = {"name": name, "path": "scripts/a.py"}
    skill = {"name": "douyin-publisher", "scripts": [script]}
    assert _problems(SKILL, skill=skill) == ([] if ok else ["/skill/scripts/0/name"])
    operations = [_operation(name=name)]
    assert _problems(FUNCTION, operations=operations) == ([] if ok else ["/operations/0/name"])


def test_duplicate_action_names() -> None:
    names = ["a", "b", "a", "a"]
    operations = [_operation(name=name) for name in names]
    assert _problems(FUNCTION, operations=operations) == [
        "/operations/2/name",
        "/operations/3/name",
    ]
    scripts = [{"name": name, "path": "scripts/a.py"} for name in names]
    problems = _problems(SKILL, skill={"name": "douyin-publisher", "scripts": scripts})
    assert problems == ["/skill/scripts/2/name", "/skill/scripts/3/name"]


@pytest.mark.parametrize(
    ("path", "ok"),
    [
        ("scripts/a.py", True),
        ("scripts/tools/数据.py", True),
        ("scripts/../a.py", False),
        ("scripts/./a.py", False),
        ("scripts//a.py", False),
        ("scripts/a\\b.py", False),
        ("scripts/c:a.py", False),
        ("scripts/a\u200b.py", False),
        ("scripts/cafe\u0301.py", False),
        ("scripts/a.py\n", False),
        ("scripts/a.PY", False),
        ("scripts/a.sh", False),
        ("scripts/.py", False),
        ("/scripts/a.py", False),
        ("a.py", False),
        ("scripts/2/3/4/5/6/7/8.py", True),
        ("scripts/2/3/4/5/6/7/8/9.py", False),
        (f"scripts/{'a' * 97}.py", True),
        (f"scripts/{'a' * 98}.py", False),
    ],
    ids=lambda value: ascii(value)[:32],
)
def test_script_path(path: str, ok: bool) -> None:
    skill = {"name": "douyin-publisher", "scripts": [{"name": "a", "path": path}]}
    assert _problems(SKILL, skill=skill) == ([] if ok else ["/skill/scripts/0/path"])


# ---------------------------------------------------------------- 内嵌的 JSON Schema


@pytest.mark.parametrize(
    ("schema", "problems"),
    [
        ({"type": "string"}, ["/type"]),
        ({"additionalProperties": True}, ["/additionalProperties"] * 2),
        ({"title": "x"}, ["/title"]),
        ({"properties": []}, ["/properties"]),
        ({"properties": {"a": {}}}, ["/properties/a/type"]),
        ({"properties": {"a": 1}}, ["/properties/a"]),
        ({"properties": {"a": {"type": ["string"]}}}, ["/properties/a/type"]),
        ({"properties": {"a": {"type": "null"}}}, ["/properties/a/type"]),
        ({"properties": {"a": {"type": "string", "items": {}}}}, ["/properties/a/items"]),
        ({"properties": {"a": {"type": "string", "format": "x"}}}, ["/properties/a/format"]),
        ({"properties": {"a/b": {"type": "string", "anyOf": []}}}, ["/properties/a~1b/anyOf"]),
        ({"properties": {"ctx": {"type": "string"}}}, ["/properties/ctx"]),
        ({"properties": {"a": {"type": "string", "enum": []}}}, ["/properties/a/enum"]),
        ({"properties": {"a": {"type": "string", "enum": ["x", 1]}}}, ["/properties/a/enum/1"]),
        ({"properties": {"a": {"type": "integer", "default": 1.0}}}, []),
        ({"properties": {"a": {"type": "integer", "default": 1.5}}}, ["/properties/a/default"]),
        ({"properties": {"a": {"type": "integer", "default": True}}}, ["/properties/a/default"]),
        (
            {"properties": {"a": {"type": "number", "minimum": 2, "maximum": 1}}},
            ["/properties/a/minimum"],
        ),
        ({"properties": {"a": {"type": "string", "maxLength": -1}}}, ["/properties/a/maxLength"]),
        ({"properties": {"a": {"type": "array", "maxItems": "1"}}}, ["/properties/a/maxItems"]),
        ({"required": "a"}, ["/required"]),
        ({"required": ["a"]}, ["/required/0"]),
        ({"properties": {"a": {"type": "string"}}, "required": ["a", "a"]}, ["/required"]),
        ({"description": 1}, ["/description"]),
    ],
    ids=lambda value: json.dumps(value)[:60],
)
def test_input_schema(schema: dict[str, Any], problems: list[str]) -> None:
    """同一处可能有两条说明不同的问题。"""
    prefix = "/operations/0/inputSchema"
    assert _problems(FUNCTION, **_input(**schema)) == [f"{prefix}{path}" for path in problems]


def _property(**item: Any) -> dict[str, Any]:
    return {"properties": {"a": item}}


@pytest.mark.parametrize(
    ("schema", "problems"),
    [
        ({"properties": {"a\u200bb": {"type": "string"}}}, ["/properties/a\\u200bb"]),
        ({"properties": {"a\n": {"type": "string"}}}, ["/properties/a\\u000a"]),
        (
            _property(type="object", properties={"b\u202e": {"type": "string"}}),
            ["/properties/a/properties/b\\u202e"],
        ),
        (
            _property(type="string", enum=["x", "x\u2028", "\u200b"]),
            [f"/properties/a/enum/{i}" for i in (1, 2)],
        ),
        (
            _property(type="object", enum=[{"k\u200b": 1}, {"k": ["\u200b"]}]),
            [f"/properties/a/enum/{i}" for i in (0, 1)],
        ),
        (_property(type="string", default="x\u200b"), ["/properties/a/default"]),
        (_property(type="string", default="x\r\ny"), ["/properties/a/default"]),
        (_property(type="array", default=["x", {"k": "\x7f"}]), ["/properties/a/default"]),
        (_property(type="integer", default="\u200b"), ["/properties/a/default"] * 2),
        (_property(type="string", default="第一行\n\t第二行", enum=[",", "\t", "\n"]), []),
        # 这两个关键字本来就不能用，只报一次
        (_property(type="string", const="x\u200b"), ["/properties/a/const"]),
        (_property(type="string", examples=["x\u200b"]), ["/properties/a/examples"]),
    ],
    ids=ascii,
)
def test_hidden_characters_in_schemas(schema: dict[str, Any], problems: list[str]) -> None:
    """属性名和取值会给模型、管理员看。取值里可以有换行和制表符。"""
    found = _problems(FUNCTION, **_input(**schema))
    assert found == [f"/operations/0/inputSchema{path}" for path in problems]
    operation = _operation(outputSchema={"type": "object"} | schema)
    found = _problems(FUNCTION, operations=[operation])
    assert found == [f"/operations/0/outputSchema{path}" for path in problems]


def _nested(depth: int) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string"}
    for _ in range(depth - 1):
        schema = {"type": "object", "properties": {"a": schema}}
    return {"a": schema}


def test_schema_depth() -> None:
    """参数是第 1 层。"""
    assert _problems(FUNCTION, **_input(properties=_nested(3))) == []
    path = "/operations/0/inputSchema" + "/properties/a" * 4
    assert _problems(FUNCTION, **_input(properties=_nested(4))) == [path]


def test_schema_property_count() -> None:
    """各层的属性加在一起算。"""
    inner = {"type": "object", "properties": {f"i{n}": {"type": "string"} for n in range(25)}}
    outer = {f"o{n}": {"type": "string"} for n in range(24)}
    assert _problems(FUNCTION, **_input(properties=outer | {"inner": inner})) == []
    more = outer | {"inner": inner, "one_more": {"type": "string"}}
    assert _problems(FUNCTION, **_input(properties=more)) == ["/operations/0/inputSchema"]


def test_output_schema() -> None:
    """根也要是 object，但不用写 additionalProperties；ctx 不是保留名。"""
    good = {"type": "object", "properties": {"ctx": {"type": "string"}}}
    assert _problems(FUNCTION, operations=[_operation(outputSchema=good)]) == []
    bad = _operation(outputSchema={"type": "array"})
    assert _problems(FUNCTION, operations=[bad]) == ["/operations/0/outputSchema/type"]


def _config(name: str = "a", **item: Any) -> dict[str, Any]:
    return {"type": "object", "properties": {name: {"type": "string"} | item}}


@pytest.mark.parametrize(
    ("config", "problems"),
    [
        ({}, ["/type"]),
        ({"type": "object"}, []),
        ({"type": "object", "additionalProperties": False}, ["/additionalProperties"]),
        ({"type": "object", "properties": {"a": 1}}, ["/properties/a"]),
        ({"type": "object", "required": ["a"]}, ["/required/0"]),
        (_config("API"), ["/properties/API"]),
        (_config("a" * 65), [f"/properties/{'a' * 65}"]),
        (_config("home"), ["/properties/home"]),
        (_config("https_proxy"), ["/properties/https_proxy"]),
        (_config("python_path"), ["/properties/python_path"]),
        (_config("ld_library_path"), ["/properties/ld_library_path"]),
        (_config(type="array"), ["/properties/a/type"]),
        (_config(type="object"), ["/properties/a/type"]),
        (_config(enum=["x"]), ["/properties/a/enum"]),
        (_config(title=1), ["/properties/a/title"]),
        (_config(default=1), ["/properties/a/default"]),
        (_config(type="integer", default=1), []),
        (_config(default="x\u200b"), ["/properties/a/default"]),
        (_config(default="第一行\n第二行"), []),
        (_config("a\u200b"), ["/properties/a\\u200b"]),
        (_config(**{"x-secret": True}), []),
        (_config(**{"x-secret": "yes"}), ["/properties/a/x-secret"]),
        (_config(type="number", **{"x-secret": True}), ["/properties/a/type"]),
        (_config(default="x", **{"x-secret": True}), ["/properties/a/default"]),
        (_config(default="x", **{"x-secret": False}), []),
    ],
    ids=lambda value: json.dumps(value)[:60],
)
def test_config(config: dict[str, Any], problems: list[str]) -> None:
    assert _problems(FUNCTION, config=config) == [f"/config{path}" for path in problems]


def test_config_item_count() -> None:
    items = {f"n{index}": {"type": "string"} for index in range(21)}
    assert _problems(FUNCTION, config={"type": "object", "properties": items}) == [
        "/config/properties"
    ]
    items.popitem()
    assert _problems(FUNCTION, config={"type": "object", "properties": items}) == []


# ---------------------------------------------------------------- 一起报


def test_all_problems_are_reported_together() -> None:
    problems = _problems(
        FUNCTION,
        id="com.example/other",
        license="nope",
        platform="latest",
        author="x",
        permissions={"network": ["192.0.2.1", "ok.example.com", "Bad.example.com"]},
        operations=[_operation(name="A"), _operation(inputSchema={"type": "object"})],
        config=_config("path"),
    )
    assert set(problems) == {
        "/author",
        "/license",
        "/platform",
        "/permissions/network/0",
        "/permissions/network/2",
        "/operations/0/name",
        "/operations/1/inputSchema/additionalProperties",
        "/config/properties/path",
    }


@pytest.mark.parametrize("count", [100, 101, 4000])
def test_at_most_one_hundred_issues(count: int) -> None:
    raw = json.dumps(dict.fromkeys(map(str, range(count))) | FUNCTION).encode()
    assert len(_raw_problems(raw)) == 100


@pytest.mark.parametrize("char", ["a", "\u200b"])
def test_long_names_are_cut_in_the_report(char: str) -> None:
    _, issues = rules.inspect_manifest(json.dumps(FUNCTION | {char * 10_000: 1}).encode())
    assert len(issues) == 1
    assert len(issues[0].path) == 1000
    schema = _input(**{"b" * 50_000: 1})
    _, issues = rules.inspect_manifest(json.dumps(FUNCTION | schema).encode())
    assert [len(issue.message) <= 500 for issue in issues] == [True]
