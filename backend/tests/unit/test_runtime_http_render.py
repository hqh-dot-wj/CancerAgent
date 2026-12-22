"""HTTP 请求节点的渲染：占位符的值按位置编码（agent-v1.md 第 3.3 节，toolhub-v1.md 8.6）。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.agent.dsl import HttpBody, HttpPair, HttpRequestConfig
from app.runtime.engine.context import NodeExecutionError
from app.runtime.enums import RunErrorCode
from app.runtime.nodes.http_render import (
    http_call,
    render_body,
    render_headers,
    render_json,
    render_plain,
    render_url,
)
from tests.helpers.runtime_fakes import FakeNodeContext

pytestmark = pytest.mark.unit

BASE = "https://api.example.com"


def _resolver(**values: Any) -> Any:
    """start.<名字> → 值。"""
    ctx = FakeNodeContext()
    for name, value in values.items():
        ctx.set("start", name, value)
    return ctx.resolve


def _ph(name: str) -> str:
    return "{{#start." + name + "#}}"


def _http_failed(work: Any) -> NodeExecutionError:
    with pytest.raises(NodeExecutionError) as caught:
        work()
    assert caught.value.code is RunErrorCode.HTTP_FAILED
    return caught.value


# ---------------------------------------------------------------- 地址


@pytest.mark.parametrize(
    ("value", "encoded"),
    [
        ("a/b", "a%2Fb"),
        ("中 文", "%E4%B8%AD%20%E6%96%87"),
        ("a?b#c&d=e+f", "a%3Fb%23c%26d%3De%2Bf"),
        ("100%", "100%25"),
        ("a.b-c_d~e", "a.b-c_d~e"),
        (None, ""),
        (42, "42"),
        (True, "true"),
        ({"k": "v"}, "%7B%22k%22%3A%22v%22%7D"),
        (["a", 1], "%5B%22a%22%2C1%5D"),
    ],
)
def test_path_values_are_percent_encoded_per_segment(value: Any, encoded: str) -> None:
    template = f"{BASE}/v1/users/{_ph('id')}/orders"
    assert render_url(template, _resolver(id=value)) == f"{BASE}/v1/users/{encoded}/orders"


@pytest.mark.parametrize(
    ("value", "encoded"),
    [
        ("a b", "a+b"),
        ("a&b=c", "a%26b%3Dc"),
        ("中", "%E4%B8%AD"),
        ("a/b?c#d", "a%2Fb%3Fc%23d"),
        ("+", "%2B"),
        (None, ""),
        ({"k": [1]}, "%7B%22k%22%3A%5B1%5D%7D"),
    ],
)
def test_query_string_values_are_form_encoded(value: Any, encoded: str) -> None:
    template = f"{BASE}/search?q={_ph('q')}&page=1"
    assert render_url(template, _resolver(q=value)) == f"{BASE}/search?q={encoded}&page=1"


def test_the_part_follows_question_marks_and_hashes_in_the_literal_text() -> None:
    template = f"{BASE}/{_ph('a')}/x?y={_ph('b')}#top-{_ph('c')}"
    resolve = _resolver(a="p q", b="p q", c="p q")
    assert render_url(template, resolve) == f"{BASE}/p%20q/x?y=p+q#top-p%20q"


def test_a_question_mark_in_a_path_value_does_not_start_the_query() -> None:
    template = f"{BASE}/{_ph('a')}/{_ph('b')}"
    assert render_url(template, _resolver(a="x?y", b="p q")) == f"{BASE}/x%3Fy/p%20q"


def test_urls_without_placeholders_are_kept_as_written() -> None:
    assert render_url(f"{BASE}/a b?c=d", _resolver()) == f"{BASE}/a b?c=d"
    assert render_url(f"{BASE}:8443", _resolver()) == f"{BASE}:8443"


@pytest.mark.parametrize(
    "template",
    [
        "https://{{#start.host#}}/v1",
        "https://api.example.com{{#start.path#}}",
        "https://api.example.com:{{#start.port#}}/v1",
        "https://user@{{#start.host#}}/v1",
        "https://api.{{#start.host#}}.com/v1",
        "{{#start.base#}}/v1",
        "api.example.com/{{#start.path#}}",
        "//api.example.com/{{#start.path#}}",
        "",
    ],
)
def test_scheme_host_and_port_must_be_literal(template: str) -> None:
    resolve = _resolver(host="evil.example", path="/x", port=80, base=BASE)
    _http_failed(lambda: render_url(template, resolve))


@pytest.mark.parametrize("value", [".", ".."])
def test_path_values_cannot_become_dot_segments(value: str) -> None:
    _http_failed(lambda: render_url(f"{BASE}/v1/{_ph('id')}/x", _resolver(id=value)))


def test_dot_segments_built_from_values_and_text_are_rejected_too() -> None:
    _http_failed(lambda: render_url(f"{BASE}/v1/.{_ph('id')}/x", _resolver(id=".")))
    _http_failed(lambda: render_url(f"{BASE}/v1/{_ph('a')}{_ph('b')}", _resolver(a=".", b=".")))


def test_dots_written_by_the_builder_or_inside_a_segment_are_allowed() -> None:
    assert render_url(f"{BASE}/v1/../{_ph('id')}", _resolver(id="a")) == f"{BASE}/v1/../a"
    assert render_url(f"{BASE}/v1/{_ph('id')}", _resolver(id="...")) == f"{BASE}/v1/..."
    assert render_url(f"{BASE}/v1?p={_ph('id')}", _resolver(id="..")) == f"{BASE}/v1?p=.."


# ---------------------------------------------------------------- query、请求头、表单、文本


def test_query_pairs_are_handed_over_unencoded() -> None:
    config = HttpRequestConfig(
        url=f"{BASE}/search",
        query=[
            HttpPair(name="q", value=f"关键词 {_ph('q')}"),
            HttpPair(name="q", value=_ph("n")),
            HttpPair(name="empty", value=_ph("none")),
        ],
    )
    call = http_call(config, _resolver(q="a&b", n=3, none=None))
    assert call.query == (("q", "关键词 a&b"), ("q", "3"), ("empty", ""))
    assert call.url == f"{BASE}/search"


def test_headers_are_rendered_and_reject_line_breaks() -> None:
    pairs = [HttpPair(name="X-Trace", value=f"t-{_ph('id')}")]
    assert render_headers(pairs, _resolver(id={"a": 1})) == (("X-Trace", 't-{"a":1}'),)
    for bad in ("a\r\nX-Evil: 1", "a\nb", "a\rb", "a\x00b"):
        error = _http_failed(lambda bad=bad: render_headers(pairs, _resolver(id=bad)))
        assert "X-Trace" in error.message


def test_form_bodies_are_form_encoded() -> None:
    body = HttpBody(
        kind="form",
        form=[
            HttpPair(name="name", value=_ph("name")),
            HttpPair(name="note", value=f"备注：{_ph('note')}"),
            HttpPair(name="tags", value=_ph("tags")),
        ],
    )
    rendered = render_body(body, _resolver(name="a b&c=d", note=None, tags=["x", "y"]))
    expected = "name=a+b%26c%3Dd&note=%E5%A4%87%E6%B3%A8%EF%BC%9A&tags=%5B%22x%22%2C%22y%22%5D"
    assert rendered == expected.encode("ascii")


def test_text_bodies_are_plain_utf8_without_cutting() -> None:
    long_value = "长" * 50_000
    body = HttpBody(kind="text", content=f"开头 {_ph('v')} 结尾")
    assert render_body(body, _resolver(v=long_value)) == f"开头 {long_value} 结尾".encode()
    assert render_plain(f"{_ph('v')}|{_ph('n')}", _resolver(v=None, n=1.5)) == "|1.5"


def test_no_body_is_none() -> None:
    assert render_body(HttpBody(kind="none", content="ignored"), _resolver()) is None


# ---------------------------------------------------------------- JSON 请求体


@pytest.mark.parametrize(
    ("value", "inside", "decoded"),
    [
        ('他说"你好"\\n', '他说\\"你好\\"\\\\n', '他说"你好"\\n'),
        ("第一行\n第二行\t", "第一行\\n第二行\\t", "第一行\n第二行\t"),
        ("</script>", "</script>", "</script>"),
        (None, "", ""),
        (12, "12", "12"),
        ({"k": "v"}, '{\\"k\\":\\"v\\"}', '{"k":"v"}'),
        (["a"], '[\\"a\\"]', '["a"]'),
    ],
)
def test_placeholders_inside_quotes_are_string_escaped(
    value: Any, inside: str, decoded: str
) -> None:
    rendered = render_json('{"text": "前缀 ' + _ph("v") + '"}', _resolver(v=value))
    assert rendered == '{"text": "前缀 ' + inside + '"}'
    assert json.loads(rendered) == {"text": "前缀 " + decoded}


@pytest.mark.parametrize(
    ("value", "literal"),
    [
        ("文本", '"文本"'),
        ('a"b', '"a\\"b"'),
        (None, "null"),
        (3, "3"),
        (2.5, "2.5"),
        (False, "false"),
        ({"k": [1, {"n": None}]}, '{"k":[1,{"n":null}]}'),
        ([], "[]"),
    ],
)
def test_bare_placeholders_become_json_values(value: Any, literal: str) -> None:
    rendered = render_json('{"v": ' + _ph("v") + ', "n": 1}', _resolver(v=value))
    assert rendered == '{"v": ' + literal + ', "n": 1}'
    assert json.loads(rendered) == {"v": value, "n": 1}


def test_escaped_quotes_in_the_template_keep_the_string_state() -> None:
    template = '{"a": "x\\"y ' + _ph("v") + '", "b": ' + _ph("n") + "}"
    rendered = render_json(template, _resolver(v='"', n=None))
    assert json.loads(rendered) == {"a": 'x"y "', "b": None}


def test_placeholders_in_keys_are_escaped_as_strings() -> None:
    rendered = render_json('{"' + _ph("k") + '": 1}', _resolver(k='a"b'))
    assert json.loads(rendered) == {'a"b': 1}


def test_string_values_cannot_break_out_of_their_quotes() -> None:
    injected = '", "admin": true, "x": "'
    rendered = render_json('{"name": "' + _ph("v") + '"}', _resolver(v=injected))
    assert json.loads(rendered) == {"name": injected}


@pytest.mark.parametrize(
    ("template", "value"),
    [
        ('{"a": ' + _ph("v"), 1),  # 缺右括号
        ('{"a": ' + _ph("v") + "1}", "x"),  # 值和后面的字面量连不成合法的值
        ('{"a": "' + _ph("v") + "}", "x"),  # 引号没闭合
        ('{"a": NaN}', None),
        ('{"a": Infinity}', None),
        ("", None),
        ("[" * 100_000 + "]" * 100_000, None),  # 嵌套太深，解析不了
    ],
    ids=["unclosed", "glued", "open-string", "nan", "infinity", "empty", "deep"],
)
def test_rendered_json_must_parse(template: str, value: Any) -> None:
    error = _http_failed(lambda: render_json(template, _resolver(v=value)))
    assert "JSON" in error.message


def test_a_placeholder_right_after_a_backslash_in_a_string_is_rejected() -> None:
    template = '{"a": "x\\' + _ph("v") + '"}'
    _http_failed(lambda: render_json(template, _resolver(v="n")))


def test_json_bodies_are_utf8_bytes() -> None:
    body = HttpBody(kind="json", content='{"q": "' + _ph("q") + '"}')
    assert render_body(body, _resolver(q="中文")) == '{"q": "中文"}'.encode()


# ---------------------------------------------------------------- 整个请求


def test_http_call_carries_method_auth_and_timeout() -> None:
    config = HttpRequestConfig.model_validate(
        {
            "method": "POST",
            "url": f"{BASE}/v1/{_ph('id')}",
            "headers": [{"name": "Accept", "value": "application/json"}],
            "body": {"kind": "json", "content": '{"id": ' + _ph("id") + "}"},
            "auth": {"kind": "credential", "credential_id": "hcred_1"},
            "timeout_ms": 5000,
        }
    )
    call = http_call(config, _resolver(id="u 1"))
    assert (call.method, call.url) == ("POST", f"{BASE}/v1/u%201")
    assert call.headers == (("Accept", "application/json"),)
    assert call.body == b'{"id": "u 1"}'
    assert (call.body_kind, call.credential_id, call.timeout_ms) == ("json", "hcred_1", 5000)


def test_http_call_without_credential() -> None:
    blank = HttpRequestConfig.model_validate(
        {"url": BASE, "auth": {"kind": "credential", "credential_id": ""}}
    )
    assert http_call(blank, _resolver()).credential_id is None
    assert http_call(HttpRequestConfig(url=BASE), _resolver()).credential_id is None


@pytest.mark.parametrize(
    "config",
    [
        {"url": f"{BASE}/{_ph('v')}"},
        {"url": BASE, "query": [{"name": "q", "value": _ph("v")}]},
        {"url": BASE, "headers": [{"name": "X-A", "value": _ph("v")}]},
        {"url": BASE, "body": {"kind": "text", "content": _ph("v")}},
        {"url": BASE, "body": {"kind": "json", "content": '{"a": "' + _ph("v") + '"}'}},
        {"url": BASE, "body": {"kind": "form", "form": [{"name": "a", "value": _ph("v")}]}},
    ],
    ids=["path", "query", "header", "text", "json", "form"],
)
def test_values_that_cannot_be_utf8_encoded_fail(config: dict[str, Any]) -> None:
    model = HttpRequestConfig.model_validate(config)
    _http_failed(lambda: http_call(model, _resolver(v="坏\ud800字符")))
