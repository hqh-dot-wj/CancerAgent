"""请求的校验（5.4）：形状不对就不执行，运行器以 EXIT_BAD_REQUEST 退出。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from runner.protocol import DEFAULT_ENTRY, OUTPUT_MAX_DEPTH, SOURCE_MAX_BYTES
from runner.request import RequestError, parse_request
from tests.runner.helpers import make_limits, make_request


def _line(**fields: Any) -> bytes:
    """一行请求，fields 原样盖掉同名字段（包括 source、limits）。"""
    request = {**make_request("def main():\n    return {}\n"), **fields}
    return json.dumps(request).encode()


def _nested(depth: int) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for _ in range(depth - 1):
        value = {"a": value}
    return value


def test_parses_a_valid_request() -> None:
    request = parse_request(_line(arguments={"x": 1}, env={"API_KEY": "k" * 8}, extra="ignored"))
    assert request["kind"] == "code"
    assert request["entry"] == "main"
    assert request["arguments"] == {"x": 1}
    assert request["env"] == {"API_KEY": "k" * 8}
    assert "extra" not in request
    assert request["limits"] == make_limits()


@pytest.mark.parametrize("entry", [None, ""])
def test_empty_entry_means_main(entry: str | None) -> None:
    assert parse_request(_line(entry=entry))["entry"] == DEFAULT_ENTRY


def test_proxy_variables_are_allowed_in_env() -> None:
    env = {"https_proxy": "http://proxy:3128", "NO_PROXY": "localhost"}
    assert parse_request(_line(env=env))["env"] == env


@pytest.mark.parametrize(
    "line",
    [
        b"not json",
        b"[1, 2]",
        b'{"v": 1, "x": NaN}',
        b"\xff\xfe",
    ],
)
def test_rejects_lines_that_are_not_json_objects(line: bytes) -> None:
    with pytest.raises(RequestError):
        parse_request(line)


@pytest.mark.parametrize(
    "fields",
    [
        {"v": 2},
        {"v": True},
        {"v": "1"},
        {"kind": "shell"},
        {"kind": None},
        {"source": ""},
        {"source": 1},
        {"source": "x" * (SOURCE_MAX_BYTES + 1)},
        {"entry": "class"},
        {"entry": "1abc"},
        {"entry": "os.system"},
        {"entry": 3},
        {"arguments": []},
        {"arguments": _nested(OUTPUT_MAX_DEPTH + 1)},
        {"config": None},
        {"idempotency_key": 1},
        {"env": []},
        {"env": {"PATH": "/x"}},
        {"env": {"api_key": "value"}},
        {"env": {"PYTHONPATH": "/x"}},
        {"env": {"LD_PRELOAD": "/x"}},
        {"env": {"LD_LIBRARY_PATH": "/x"}},
        {"env": {"API_KEY": 1}},
        {"env": {"API_KEY": "a\u0000b"}},
        {"limits": None},
        {"limits": {"timeout_ms": 1000}},
        {"limits": make_limits(timeout_ms=0)},
        {"limits": make_limits(timeout_ms=True)},
        {"limits": make_limits(memory_mb=16)},
        {"limits": make_limits(output_bytes=1.5)},
        {"redact": "test-secret-value-01"},
        {"redact": [1]},
        {"redact": ["a\u0000b"]},
        {"egress": 1},
        {"egress": "true"},
    ],
)
def test_rejects_malformed_fields(fields: dict[str, Any]) -> None:
    with pytest.raises(RequestError):
        parse_request(_line(**fields))


def test_rejects_lone_surrogates_in_source() -> None:
    data = make_request("x")
    text = json.dumps(data).replace('"x"', '"\\ud800"', 1)
    with pytest.raises(RequestError, match="代理字符"):
        parse_request(text.encode())


def test_nesting_up_to_the_limit_is_accepted() -> None:
    nested = _nested(OUTPUT_MAX_DEPTH)
    assert parse_request(_line(arguments=nested))["arguments"] == nested


def test_source_size_is_counted_in_utf8_bytes() -> None:
    fits = "注" * (SOURCE_MAX_BYTES // len("注".encode()))
    assert parse_request(_line(source=fits))["source"] == fits
    with pytest.raises(RequestError):
        parse_request(_line(source=fits + "注"))


def test_redact_and_egress_default_when_missing() -> None:
    request = parse_request(_line())
    assert request["redact"] == []
    assert request["egress"] is False
    assert parse_request(_line(redact=None, egress=None))["redact"] == []


def test_redact_and_egress_are_read() -> None:
    request = parse_request(_line(redact=["test-secret-value-01", "密钥-test-02"], egress=True))
    assert request["redact"] == ["test-secret-value-01", "密钥-test-02"]
    assert request["egress"] is True


def test_redact_rejects_lone_surrogates() -> None:
    line = _line().replace(b'"limits"', b'"redact": ["\\ud800-test-secret"], "limits"')
    with pytest.raises(RequestError):
        parse_request(line)
