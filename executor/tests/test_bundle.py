"""带包的执行请求（store-v1.md 8.1）：每种执行能带哪些字段、写法和上限、交给运行器的那一行。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.bundle import ENV_VALUE_MAX_BYTES, INVALID_CODE
from app.errors import ExecutorError
from app.generated.executor.v1 import executor_pb2
from app.plan import ExecutionPlan, request_line
from app.validation import validate_request
from runner.protocol import (
    PACKAGE_MAX_BYTES,
    SCRIPT_ARG_MAX_BYTES,
    SCRIPT_MAX_ARGS,
    SNAPSHOT_MAX_BYTES,
)
from runner.request import parse_request
from tests.package_support import function_fields, package_fields, script_fields
from tests.redaction_support import SECRET
from tests.support import make_request, make_settings

SETTINGS = make_settings()
PACKAGE = b"PK-package-bytes"
PLAIN_KEYS = {
    "v",
    "kind",
    "source",
    "entry",
    "arguments",
    "config",
    "idempotency_key",
    "env",
    "limits",
    "redact",
    "egress",
}
CODE = executor_pb2.EXECUTION_KIND_CODE
ANALYZE = executor_pb2.EXECUTION_KIND_ANALYZE
FUNCTION = executor_pb2.EXECUTION_KIND_FUNCTION


def _function(**fields: Any) -> ExecutionPlan:
    base = function_fields(PACKAGE, "app.main:run")
    return validate_request(make_request(**{**base, **fields}), SETTINGS)


def _script(**fields: Any) -> ExecutionPlan:
    return validate_request(make_request(**{**script_fields(PACKAGE), **fields}), SETTINGS)


def _detail(error: pytest.ExceptionInfo[ExecutorError]) -> str:
    assert (error.value.status_code, error.value.code) == (422, INVALID_CODE)
    assert error.value.detail is not None
    return error.value.detail


# ---------------------------------------------------------------- 交给运行器的那一行


def test_requests_without_a_package_keep_the_same_line() -> None:
    plan = validate_request(make_request(), SETTINGS)
    assert plan.payload is None
    assert set(json.loads(plan.line)) == PLAIN_KEYS


def test_function_package_line() -> None:
    plan = _function(config_json=b'{"unit": "c"}', arguments_json=b'{"x": 1}')
    request = json.loads(plan.line)
    assert set(request) == PLAIN_KEYS | {"script", "args", "blocks"}
    assert (request["source"], request["entry"]) == ("", "app.main:run")
    assert request["blocks"] == {"package": len(PACKAGE), "workspace": 0}
    assert (request["config"], request["arguments"]) == ({"unit": "c"}, {"x": 1})
    assert PACKAGE not in plan.line
    assert plan.payload is not None
    assert plan.payload.intact is True


def test_script_line() -> None:
    """脚本没有 ctx：配置转大写进环境变量，config 不再传；脱敏名单里只有密钥。"""
    config = {"platform": "示例", "retries": 3, "ratio": 0.5, "dry_run": True, "note": None}
    plan = _script(
        args=["--title", "周报"],
        workspace=b"snapshot",
        config_json=json.dumps(config).encode(),
        secrets={"API_KEY": SECRET},
    )
    request = json.loads(plan.line)
    assert (request["kind"], request["script"]) == ("script", "scripts/run.py")
    assert request["args"] == ["--title", "周报"]
    assert request["env"] == {
        "PLATFORM": "示例",
        "RETRIES": "3",
        "RATIO": "0.5",
        "DRY_RUN": "true",
        "API_KEY": SECRET,
    }
    assert (request["config"], request["redact"]) == ({}, [SECRET])
    assert request["blocks"] == {"package": len(PACKAGE), "workspace": len(b"snapshot")}


@pytest.mark.parametrize("plan", [_function(), _script(args=["a"], workspace=b"x")])
def test_runner_accepts_what_validation_accepts(plan: ExecutionPlan) -> None:
    """两边各查一遍，规则要对得上：这里放行的，运行器不能退回来。"""
    assert plan.payload is not None
    request = parse_request(plan.line.rstrip(b"\n"))
    assert request["blocks"]["package"] == len(plan.payload.package)
    assert (request["entry"], request["script"]) == (plan.entry, plan.script)


def test_scripts_may_declare_domains() -> None:
    plan = _script(allowed_domains=["api.example.test"], config_json=b'{"unit": "c"}')
    assert plan.egress is True
    request = json.loads(request_line(plan, "test-token-value-0123456789"))
    assert request["env"]["UNIT"] == "c"
    assert "test-token-value-0123456789" in request["env"]["HTTPS_PROXY"]
    assert request["redact"] == ["test-token-value-0123456789"]


def test_package_workspace_arguments_and_config_stay_out_of_repr() -> None:
    plan = _script(args=["ARG-MARK"], workspace=b"SNAP-MARK", config_json=b'{"a": "CONF-MARK"}')
    for marker in ("PK-package", "ARG-MARK", "SNAP-MARK", "CONF-MARK"):
        assert marker not in repr(plan)


# ---------------------------------------------------------------- 哪种执行能带什么


@pytest.mark.parametrize(
    "fields",
    [
        {"kind": CODE, **package_fields(PACKAGE)},
        {"kind": ANALYZE, **package_fields(PACKAGE)},
        {"kind": CODE, "workspace": b"x"},
        {"kind": FUNCTION, "workspace": b"x"},
        {"kind": CODE, "script": "scripts/run.py"},
        {"kind": FUNCTION, "args": ["x"]},
        {"kind": FUNCTION, "package_sha256": "0" * 64},
    ],
)
def test_other_kinds_cannot_carry_these_fields(fields: dict[str, Any]) -> None:
    with pytest.raises(ExecutorError) as caught:
        validate_request(make_request(**fields), SETTINGS)
    _detail(caught)


@pytest.mark.parametrize(
    "fields",
    [
        {"source": "x = 1"},
        {"entry": ""},
        {"entry": "main"},
        {"entry": "app.main:"},
        {"entry": "app/main.py:run"},
        {"entry": "应用:run"},
        {"entry": "x:" + "y" * 199},
        {"script": "scripts/run.py"},
        {"args": ["x"]},
        {"workspace": b"x"},
        {"package_sha256": ""},
        {"package_sha256": "0" * 63},
        {"package_sha256": "A" * 64},
        {"package": bytes(PACKAGE_MAX_BYTES + 1)},
    ],
)
def test_bad_function_package_requests(fields: dict[str, Any]) -> None:
    with pytest.raises(ExecutorError) as caught:
        _function(**fields)
    _detail(caught)


@pytest.mark.parametrize(
    "fields",
    [
        {"package": b"", "package_sha256": ""},
        {"source": "x = 1"},
        {"entry": "main"},
        {"arguments_json": b'{"x": 1}'},
        {"script": ""},
        {"script": "run.py"},
        {"script": "scripts/../run.py"},
        {"script": "scripts/run.sh"},
        {"script": "scripts/a/b/c/d/e/f/g/h.py"},
        {"args": [""] * (SCRIPT_MAX_ARGS + 1)},
        {"args": ["x" * (SCRIPT_ARG_MAX_BYTES + 1)]},
        {"args": ["a\x00b"]},
        {"workspace": bytes(SNAPSHOT_MAX_BYTES + 1)},
        {"request_id": "a\x00b"},
        {"request_id": "x" * (ENV_VALUE_MAX_BYTES + 1)},
    ],
)
def test_bad_script_requests(fields: dict[str, Any]) -> None:
    with pytest.raises(ExecutorError) as caught:
        _script(**fields)
    _detail(caught)


def test_values_at_the_limit_are_fine() -> None:
    package = bytes(PACKAGE_MAX_BYTES)
    plan = _script(
        **package_fields(package),
        workspace=bytes(SNAPSHOT_MAX_BYTES),
        args=["x" * SCRIPT_ARG_MAX_BYTES] * SCRIPT_MAX_ARGS,
        arguments_json=b"{}",
    )
    assert plan.payload is not None
    assert (len(plan.payload.package), len(plan.payload.workspace)) == (
        PACKAGE_MAX_BYTES,
        SNAPSHOT_MAX_BYTES,
    )
    assert plan.args == ("x" * SCRIPT_ARG_MAX_BYTES,) * SCRIPT_MAX_ARGS


def test_wrong_digest_is_left_for_the_execution() -> None:
    """请求没写错，是内容对不上：执行时返回 PACKAGE_INVALID，不是 422。"""
    plan = _function(package_sha256="0" * 64)
    assert plan.payload is not None
    assert plan.payload.intact is False


# ---------------------------------------------------------------- 配置进环境变量


@pytest.mark.parametrize(
    "config",
    [
        {"Platform": "x"},
        {"1st": "x"},
        {"a-b": "x"},
        {"": "x"},
        {"a" * 65: "x"},
        {"path": "x"},
        {"home": "x"},
        {"pythonpath": "x"},
        {"ld_preload": "x"},
        {"agentpkg_workspace": "x"},
        {"api_key": "x"},
        {"items": ["x"]},
        {"nested": {"x": 1}},
        {"text": "a\x00b"},
        {"text": "\ud800"},
        {"text": "x" * (ENV_VALUE_MAX_BYTES + 1)},
    ],
)
def test_script_config_that_cannot_be_an_environment_variable(config: dict[str, Any]) -> None:
    with pytest.raises(ExecutorError) as caught:
        _script(config_json=json.dumps(config).encode(), secrets={"API_KEY": SECRET})
    assert SECRET not in _detail(caught)


def test_script_secrets_cannot_take_the_runners_names() -> None:
    with pytest.raises(ExecutorError) as caught:
        _script(secrets={"AGENTPKG_WORKSPACE": SECRET})
    assert SECRET not in _detail(caught)


def test_function_config_is_not_limited_by_environment_rules() -> None:
    """函数从 ctx.config 读配置，照旧不查名字，也能是对象和数组。"""
    plan = _function(config_json=b'{"items": [1], "Path": {"x": 1}}')
    assert plan.config == {"items": [1], "Path": {"x": 1}}
    assert plan.config_env == {}
