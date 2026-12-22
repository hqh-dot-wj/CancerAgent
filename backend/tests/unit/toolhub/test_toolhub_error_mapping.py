"""异常 → 失败类别和错误码（docs/design/toolhub-v1.md 4.5）。

平台自己判断的几行（参数不合法、工具不可用、要重新发布）在执行侧，这里覆盖 MCP 客户端这一侧。
"""

from __future__ import annotations

import httpx2
import mcp_types
import pytest
from mcp import InputRequiredRoundsExceededError
from mcp.shared.exceptions import (
    ConnectionClosedError,
    MCPError,
    RequestTimeoutError,
    SessionNotFoundError,
    UrlElicitationRequiredError,
)
from pydantic import BaseModel, ValidationError

from app.toolhub.mcp.errors import CallFailure, classify_error
from app.toolhub.mcp.results import failure_outcome
from app.toolhub.mcp.transport import CallProbe, ResponseTooLargeError

pytestmark = pytest.mark.unit

REQUEST = httpx2.Request("POST", "https://mcp.example.com/mcp")


def _closed(cause: BaseException) -> ConnectionClosedError:
    error = ConnectionClosedError(mcp_types.CONNECTION_CLOSED, "Connection closed")
    error.__cause__ = cause
    return error


def _probe(*statuses: int, too_large: bool = False) -> CallProbe:
    return CallProbe(statuses=list(statuses), too_large=too_large)


def _row(failure: CallFailure) -> tuple[str, str, str, bool]:
    return failure.status, failure.error_code, failure.failure, failure.resync


class _Model(BaseModel):
    value: int


def _validation_error() -> ValidationError:
    try:
        _Model.model_validate({"value": "x"})
    except ValidationError as exc:
        return exc
    raise AssertionError("应当校验失败")


TIMEOUT = ("timeout", "TOOL_TIMEOUT", "timeout", False)
CONNECTION = ("failed", "TOOL_FAILED", "connection", False)
PROTOCOL = ("failed", "TOOL_FAILED", "protocol", False)
RESYNC = ("failed", "TOOL_FAILED", "protocol", True)
TOO_LARGE = ("failed", "TOOL_FAILED", "too_large", False)
INPUT = ("failed", "TOOL_FAILED", "input_required", False)
SERVER = ("failed", "TOOL_FAILED", "server", False)
AUTH = ("failed", "TOOL_FAILED", "auth", False)
PROXY = ("failed", "HTTP_TARGET_NOT_ALLOWED", "connection", False)


@pytest.mark.parametrize(
    ("exc", "probe", "expected"),
    [
        (TimeoutError(), None, TIMEOUT),
        (RequestTimeoutError(mcp_types.REQUEST_TIMEOUT, "Timed out"), None, TIMEOUT),
        (MCPError(mcp_types.REQUEST_TIMEOUT, "Timed out"), None, TIMEOUT),
        (_closed(httpx2.ReadTimeout("read", request=REQUEST)), None, TIMEOUT),
        (InputRequiredRoundsExceededError(0), None, INPUT),
        (UrlElicitationRequiredError([]), None, INPUT),
        (MCPError(mcp_types.MISSING_REQUIRED_CLIENT_CAPABILITY, "need sampling"), None, INPUT),
        (MCPError(mcp_types.INVALID_PARAMS, "Unknown tool: get_x"), None, RESYNC),
        (MCPError(mcp_types.HEADER_MISMATCH, "Header mismatch"), None, RESYNC),
        (MCPError(mcp_types.UNSUPPORTED_PROTOCOL_VERSION, "unsupported"), None, RESYNC),
        (MCPError(mcp_types.PARSE_ERROR, "bad json"), None, PROTOCOL),
        (MCPError(mcp_types.METHOD_NOT_FOUND, "Not Found"), None, PROTOCOL),
        (_validation_error(), None, PROTOCOL),
        (RuntimeError("boom"), None, PROTOCOL),
        (MCPError(mcp_types.INTERNAL_ERROR, "Server returned an error response"), None, SERVER),
        (MCPError(mcp_types.METHOD_NOT_FOUND, "x"), _probe(502), SERVER),
        (_closed(httpx2.ConnectError("refused", request=REQUEST)), None, CONNECTION),
        (_closed(httpx2.ConnectTimeout("slow", request=REQUEST)), None, CONNECTION),
        (_closed(httpx2.RemoteProtocolError("eof", request=REQUEST)), None, CONNECTION),
        (ConnectionClosedError(mcp_types.CONNECTION_CLOSED, "closed"), None, CONNECTION),
        (SessionNotFoundError(mcp_types.INVALID_REQUEST, "Session not found"), None, CONNECTION),
        (ConnectionResetError(), None, CONNECTION),
        (_closed(ResponseTooLargeError("too big", request=REQUEST)), None, TOO_LARGE),
        (
            ConnectionClosedError(mcp_types.CONNECTION_CLOSED, "x"),
            _probe(too_large=True),
            TOO_LARGE,
        ),
        (
            MCPError(mcp_types.CONNECTION_CLOSED, "SSE stream failed: exceeds 4194304 byte limit."),
            None,
            TOO_LARGE,
        ),
        (MCPError(mcp_types.INTERNAL_ERROR, "x"), _probe(401), AUTH),
        (MCPError(mcp_types.INTERNAL_ERROR, "x"), _probe(200, 403), AUTH),
        (_closed(httpx2.ProxyError("403 Forbidden", request=REQUEST)), None, PROXY),
        (MCPError(mcp_types.INTERNAL_ERROR, "x"), _probe(407), PROXY),
    ],
)
def test_error_rows(
    exc: BaseException, probe: CallProbe | None, expected: tuple[str, str, str, bool]
) -> None:
    assert _row(classify_error(exc, probe)) == expected


def test_pre_send_connection_failures_are_marked_for_retry() -> None:
    refused = classify_error(_closed(httpx2.ConnectError("refused", request=REQUEST)), None)
    assert refused.pre_send is True
    broken = classify_error(_closed(httpx2.ReadError("reset", request=REQUEST)), None)
    assert broken.pre_send is False


def test_tls_failure_is_described() -> None:
    error = _closed(httpx2.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]", request=REQUEST))
    assert "TLS" in classify_error(error, None).message


def test_exception_groups_are_unwrapped() -> None:
    inner = MCPError(mcp_types.HEADER_MISMATCH, "mismatch")
    group = ExceptionGroup("task group", [ExceptionGroup("nested", [inner])])
    assert _row(classify_error(group, None)) == RESYNC


def test_redirect_message_does_not_carry_the_location() -> None:
    error = MCPError(mcp_types.INVALID_REQUEST, "Redirect to http://10.0.0.5/x not followed")
    failure = classify_error(error, None)
    assert _row(failure) == PROTOCOL
    assert "10.0.0.5" not in failure.message


def test_server_message_is_truncated_and_redacted_in_the_outcome() -> None:
    secret = "tok-abcdefghijklmnop"
    error = MCPError(mcp_types.INTERNAL_ERROR, f"leaked {secret} " + "x" * 1000)
    failure = classify_error(error, None)
    outcome = failure_outcome(failure, secrets=(secret,), elapsed_ms=3)
    message = outcome.result.error_message or ""
    assert secret not in message
    assert len(message) <= 512
    assert (outcome.result.status, outcome.failure) == ("failed", "server")
