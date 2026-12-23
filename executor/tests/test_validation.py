"""执行请求的边界检查（4.3）：不合格是 422 EXECUTION_REQUEST_INVALID，说明里不回显值。"""

from __future__ import annotations

import json

import pytest

from app.egress_proxy.policy import pattern_allowed
from app.errors import ExecutorError
from app.generated.executor.v1 import executor_pb2
from app.validation import INVALID_CODE, domain_allowed, validate_request
from runner.protocol import (
    OUTPUT_MAX_BYTES,
    REQUEST_MAX_BYTES,
    STREAM_PREVIEW_BYTES,
    STREAM_TOTAL_MAX_BYTES,
)
from tests.support import make_request, make_settings

SETTINGS = make_settings(max_timeout_ms=60_000)


def _reject(message: executor_pb2.ExecuteRequest) -> ExecutorError:
    with pytest.raises(ExecutorError) as caught:
        validate_request(message, SETTINGS)
    assert caught.value.status_code == 422
    assert caught.value.code == INVALID_CODE
    return caught.value


def _limits(timeout_ms: int = 2000, memory_mb: int = 256) -> executor_pb2.ExecutionLimits:
    return executor_pb2.ExecutionLimits(timeout_ms=timeout_ms, memory_mb=memory_mb)


def test_valid_request_becomes_one_json_line_with_fixed_limits() -> None:
    message = make_request(
        source="def main(name):\n    return {'hi': name}\n",
        arguments_json=json.dumps({"name": "张三"}).encode(),
        secrets={"API_TOKEN": "s3cret-value"},
        limits=_limits(timeout_ms=1500, memory_mb=300),
    )
    plan = validate_request(message, SETTINGS)
    assert plan.kind == "code"
    assert plan.entry == "main"
    assert plan.tier_mb == 512
    assert plan.timeout_ms == 1500
    assert plan.line.endswith(b"\n")
    assert plan.line.count(b"\n") == 1
    assert "张三".encode() in plan.line  # 不转义非 ASCII
    request = json.loads(plan.line)
    assert request["v"] == 1
    assert request["idempotency_key"] == "req-1"
    assert request["env"] == {"API_TOKEN": "s3cret-value"}
    assert request["arguments"] == {"name": "张三"}
    assert request["config"] == {}
    assert request["limits"] == {
        "timeout_ms": 1500,
        "memory_mb": 512,
        "output_bytes": OUTPUT_MAX_BYTES,
        "stream_bytes": STREAM_PREVIEW_BYTES,
        "stream_total_bytes": STREAM_TOTAL_MAX_BYTES,
    }


def test_plan_repr_hides_source_arguments_and_secrets() -> None:
    message = make_request(
        source="def main():\n    return {'marker': 'SOURCE-MARK'}\n",
        arguments_json=b'{"x": "ARG-MARK"}',
        secrets={"API_TOKEN": "SECRET-MARK"},
    )
    text = repr(validate_request(message, SETTINGS))
    for marker in ("SOURCE-MARK", "ARG-MARK", "SECRET-MARK"):
        assert marker not in text


def test_empty_arguments_and_config_bytes_mean_empty_objects() -> None:
    # 平台发代码节点时 config_json 是空字节：按 {} 处理
    message = make_request(arguments_json=b"", config_json=b"")
    plan = validate_request(message, SETTINGS)
    assert (plan.arguments, plan.config) == ({}, {})
    request = json.loads(plan.line)
    assert (request["arguments"], request["config"]) == ({}, {})


def test_empty_entry_defaults_to_main_and_memory_zero_takes_smallest_tier() -> None:
    plan = validate_request(make_request(entry="", limits=_limits(memory_mb=0)), SETTINGS)
    assert plan.entry == "main"
    assert plan.tier_mb == 256


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": executor_pb2.EXECUTION_KIND_UNSPECIFIED},
        {"kind": 99},
        {"isolation": executor_pb2.ISOLATION_UNSPECIFIED},
        {"source": ""},
        {"source": "x" * (256 * 1024 + 1)},
        {"entry": "1abc"},
        {"entry": "class"},
        {"entry": "a-b"},
        {"entry": "f" * 129},
        {"entry": "\ufb01x"},  # 连字 fi：NFKC 后变成 fix
        {"limits": _limits(timeout_ms=0)},
        {"limits": _limits(timeout_ms=60_001)},
        {"limits": _limits(memory_mb=513)},
    ],
)
def test_rejects_bad_fields(overrides: dict[str, object]) -> None:
    _reject(make_request(**overrides))


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[1, 2]",
        b'{"x": NaN}',
        b'{"x": Infinity}',
        b'{"x": 1e400}',
        b'{"x": "\\ud800"}',
        b"\xff\xfe",
        b'{"a":' * 33 + b"1" + b"}" * 33,
    ],
)
def test_rejects_bad_json_arguments(raw: bytes) -> None:
    _reject(make_request(arguments_json=raw))
    _reject(make_request(config_json=raw))


def test_nesting_up_to_32_levels_is_accepted() -> None:
    raw = b'{"a":' * 31 + b"{}" + b"}" * 31
    plan = validate_request(make_request(arguments_json=raw), SETTINGS)
    assert plan.arguments


@pytest.mark.parametrize("name", ["lower", "PATH", "HOME", "PYTHONPATH", "HTTPS_PROXY", "1ABC"])
def test_rejects_bad_secret_names_without_echoing_them(name: str) -> None:
    error = _reject(make_request(secrets={name: "VALUE-MARK"}))
    assert name not in (error.detail or "")
    assert "VALUE-MARK" not in (error.detail or "")


def test_rejects_nul_in_secret_value_without_echoing_it() -> None:
    error = _reject(make_request(secrets={"API_TOKEN": "abc\x00VALUE-MARK"}))
    assert "VALUE-MARK" not in (error.detail or "")


def test_domains_only_for_function_tools() -> None:
    _reject(make_request(allowed_domains=["api.example.com"]))
    analyze = make_request(
        kind=executor_pb2.EXECUTION_KIND_ANALYZE, allowed_domains=["api.example.com"]
    )
    _reject(analyze)
    function = make_request(
        kind=executor_pb2.EXECUTION_KIND_FUNCTION,
        allowed_domains=["api.example.com", "*.example.org"],
    )
    plan = validate_request(function, SETTINGS)
    assert plan.allowed_domains == ("api.example.com", "*.example.org")


def test_rejects_too_many_domains() -> None:
    domains = [f"h{index}.example.com" for index in range(21)]
    _reject(make_request(kind=executor_pb2.EXECUTION_KIND_FUNCTION, allowed_domains=domains))


@pytest.mark.parametrize(
    ("domain", "allowed"),
    [
        ("api.example.com", True),
        ("*.example.com", True),
        ("xn--fsq.example", True),
        ("example", False),
        ("*.com", False),
        ("*.*.example.com", False),
        ("Example.com", False),
        ("a..b", False),
        ("-a.example.com", False),
        ("127.0.0.1", False),
        ("1.2.3.4", False),
        ("[::1]", False),
        ("a.b.123", False),
        ("a" * 64 + ".example.com", False),
        ("a.example.com.", False),
        ("a_b.example.com", False),
        ("api.example.0x1f", False),  # 最后一段以 0x 开头，像十六进制的 IP 写法
        ("*.files.0xab", False),
        ("0x1f.example.test", True),  # 只看最后一段
    ],
)
def test_domain_rules(domain: str, allowed: bool) -> None:
    assert domain_allowed(domain) is allowed


@pytest.mark.parametrize("domain", ["api.example.0x1f", "x.0x7f000001", "api.example.123"])
def test_domains_the_proxy_would_refuse_are_rejected_up_front(domain: str) -> None:
    """出口代理登记时会拒的域名，在校验时就是 422，不会等到登记时变成 SANDBOX_ERROR。"""
    assert pattern_allowed(domain) is False
    _reject(make_request(kind=executor_pb2.EXECUTION_KIND_FUNCTION, allowed_domains=[domain]))


def test_rejects_request_whose_line_exceeds_runner_limit() -> None:
    big = json.dumps({"blob": "x" * REQUEST_MAX_BYTES}).encode()
    _reject(make_request(arguments_json=big))


def test_line_limit_counts_the_newline() -> None:
    base = validate_request(make_request(arguments_json=b'{"blob":""}'), SETTINGS)
    room = REQUEST_MAX_BYTES - len(base.line)
    fits = json.dumps({"blob": "x" * room}, separators=(",", ":")).encode()
    plan = validate_request(make_request(arguments_json=fits), SETTINGS)
    assert len(plan.line) == REQUEST_MAX_BYTES
    over = json.dumps({"blob": "x" * (room + 1)}, separators=(",", ":")).encode()
    _reject(make_request(arguments_json=over))
