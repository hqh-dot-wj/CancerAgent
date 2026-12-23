"""交给运行器的那一行（5.4、6.1、第 7 节）：代理变量、脱敏名单、出网标记，以及给令牌留的位置。"""

from __future__ import annotations

import json

import pytest

from app.egress_client import new_grant
from app.egress_proxy.protocol import PROXY_USER, SANDBOX_PROXY_HOST, SANDBOX_PROXY_PORT
from app.errors import ExecutorError
from app.generated.executor.v1 import executor_pb2
from app.plan import ExecutionPlan, proxy_env, request_line
from app.sandbox.spec import EGRESS_MOUNT
from app.validation import DOMAINS_MAX, EGRESS_ENV_RESERVE_BYTES, validate_request
from runner.protocol import (
    EGRESS_SOCKET_PATH,
    PROXY_ENV_NAMES,
    PROXY_HOST,
    PROXY_PORT,
    REQUEST_MAX_BYTES,
)
from tests.redaction_support import OTHER_SECRET, SECRET
from tests.support import make_request, make_settings

SETTINGS = make_settings()
TOKEN = new_grant("exec-1", ("api.example.test",), 0.0).token


def _egress_plan(**overrides: object) -> ExecutionPlan:
    fields: dict[str, object] = {
        "kind": executor_pb2.EXECUTION_KIND_FUNCTION,
        "allowed_domains": ["api.example.test"],
        "secrets": {"API_KEY": SECRET, "OTHER_KEY": OTHER_SECRET},
    }
    fields.update(overrides)
    return validate_request(make_request(**fields), SETTINGS)


def test_runner_and_proxy_agree_on_the_sandbox_endpoints() -> None:
    assert (PROXY_HOST, PROXY_PORT) == (SANDBOX_PROXY_HOST, SANDBOX_PROXY_PORT)
    assert EGRESS_SOCKET_PATH == EGRESS_MOUNT


def test_proxy_env_points_both_spellings_at_the_forwarder() -> None:
    env = proxy_env(TOKEN)
    url = f"http://{PROXY_USER}:{TOKEN}@127.0.0.1:3128"
    assert env == {
        "HTTPS_PROXY": url,
        "https_proxy": url,
        "HTTP_PROXY": url,
        "http_proxy": url,
        "NO_PROXY": "",
        "no_proxy": "",
    }
    assert set(env) <= PROXY_ENV_NAMES


def test_line_without_domains_has_secrets_in_env_and_redact_only() -> None:
    plan = validate_request(make_request(secrets={"API_KEY": SECRET}), SETTINGS)
    request = json.loads(plan.line)
    assert request["env"] == {"API_KEY": SECRET}
    assert request["redact"] == [SECRET]
    assert request["egress"] is False
    assert plan.egress is False


def test_validated_egress_line_has_no_token_yet() -> None:
    plan = _egress_plan()
    request = json.loads(plan.line)
    assert request["egress"] is True
    assert "HTTPS_PROXY" not in request["env"]
    assert sorted(request["redact"]) == sorted([SECRET, OTHER_SECRET])


def test_line_with_token_adds_proxy_env_and_redacts_the_token() -> None:
    plan = _egress_plan()
    request = json.loads(request_line(plan, TOKEN))
    assert request["env"] == {"API_KEY": SECRET, "OTHER_KEY": OTHER_SECRET, **proxy_env(TOKEN)}
    *secret_values, token = request["redact"]
    assert sorted(secret_values) == [SECRET, OTHER_SECRET]
    assert token == TOKEN
    assert request["egress"] is True


def test_reserve_covers_what_the_token_adds() -> None:
    plan = _egress_plan(allowed_domains=[f"api{i}.example.test" for i in range(DOMAINS_MAX)])
    growth = len(request_line(plan, TOKEN)) - len(plan.line)
    assert 0 < growth <= EGRESS_ENV_RESERVE_BYTES


def test_largest_accepted_egress_request_still_fits_with_the_token() -> None:
    """校验时按没有令牌的那一行算、留出余量；能过校验的，加上令牌也不超过运行器读的上限。"""
    base = _egress_plan(arguments_json=b'{"blob":""}')
    room = REQUEST_MAX_BYTES - EGRESS_ENV_RESERVE_BYTES - len(base.line)
    fits = json.dumps({"blob": "x" * room}, separators=(",", ":")).encode()
    plan = _egress_plan(arguments_json=fits)
    assert len(plan.line) == REQUEST_MAX_BYTES - EGRESS_ENV_RESERVE_BYTES
    assert len(request_line(plan, TOKEN)) <= REQUEST_MAX_BYTES
    over = json.dumps({"blob": "x" * (room + 1)}, separators=(",", ":")).encode()
    with pytest.raises(ExecutorError):
        _egress_plan(arguments_json=over)
