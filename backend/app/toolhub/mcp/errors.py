"""异常 → 失败类别和错误码（docs/design/toolhub-v1.md 4.5）。

调用（client_pool）和管理面的连接（连接测试、注册、同步）共用一套判断，说明都是中文、不带地址和
凭据；服务给的错误说明（不可信）截短后附在后面，由调用方再按这次用到的密钥脱敏。

判断顺序：
1. 响应过大（CallProbe.too_large）、外层 asyncio.timeout；
2. 这次调用里见过的状态码：401、403 是认证失败，407 是出口代理拒绝（HTTP_TARGET_NOT_ALLOWED）；
   SDK 把没有 JSON-RPC 错误体的非 2xx 一律报成 INTERNAL_ERROR，只能靠状态码分；
3. 异常类型：MCPError 按错误码，ConnectionClosedError 看 __cause__ 里的 httpx2 异常。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from typing import Literal

import httpx2
import mcp_types
from mcp import InputRequiredRoundsExceededError
from mcp.shared.exceptions import (
    ConnectionClosedError,
    MCPError,
    RequestTimeoutError,
    SessionNotFoundError,
)
from pydantic import ValidationError

from app.toolhub.enums import CallErrorCode
from app.toolhub.mcp.contracts import McpFailure
from app.toolhub.mcp.transport import CallProbe, ResponseTooLargeError

__all__ = ["CallFailure", "classify_error", "unwrap_error"]

SERVER_MESSAGE_MAX_CHARS = 200
# SDK 对 SSE 单个事件超限的说明（httpx2.SSEError 转成的 CONNECTION_CLOSED）
_SSE_LIMIT_MARKER = "byte limit"
_REDIRECT_MARKER = "Redirect to"
_PRE_SEND_ERRORS = (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout)
_RESYNC_CODES = frozenset(
    {
        mcp_types.INVALID_PARAMS,
        mcp_types.HEADER_MISMATCH,
        mcp_types.UNSUPPORTED_PROTOCOL_VERSION,
    }
)
_INPUT_CODES = frozenset(
    {mcp_types.URL_ELICITATION_REQUIRED, mcp_types.MISSING_REQUIRED_CLIENT_CAPABILITY}
)


@dataclass(frozen=True, slots=True)
class CallFailure:
    status: Literal["failed", "timeout"]
    error_code: str
    failure: McpFailure
    message: str
    # 定义可能变了：未知工具、-32602、连续两次 HeaderMismatch、协议版本不再支持
    resync: bool = False
    pre_send: bool = False  # 请求发出之前连接就失败了（没有副作用的操作可以重试一次）


def _failed(failure: McpFailure, message: str, *, resync: bool = False) -> CallFailure:
    return CallFailure("failed", CallErrorCode.TOOL_FAILED.value, failure, message, resync)


TIMEOUT = CallFailure("timeout", CallErrorCode.TOOL_TIMEOUT.value, "timeout", "调用超时")
TOO_LARGE = _failed("too_large", "响应过大：单个响应超过 8 MiB，或 SSE 的单个事件超过 4 MiB")
INPUT_REQUIRED = _failed("input_required", "工具需要额外输入，平台不支持")
PROXY_DENIED = CallFailure(
    "failed",
    CallErrorCode.HTTP_TARGET_NOT_ALLOWED.value,
    "connection",
    "出口代理拒绝访问这个地址",
)


def unwrap_error(exc: BaseException) -> BaseException:
    """ExceptionGroup（SDK 的任务组）取第一个不是取消的叶子异常。"""
    current = exc
    while isinstance(current, BaseExceptionGroup):
        leaves = [e for e in current.exceptions if not isinstance(e, asyncio.CancelledError)]
        current = (leaves or list(current.exceptions))[0]
    return current


def _server_text(error: MCPError) -> str:
    text = " ".join(str(error.message).split())
    return text[:SERVER_MESSAGE_MAX_CHARS]


def _from_transport(error: BaseException) -> CallFailure:
    """httpx2 的异常：直接抛出的，或 ConnectionClosedError 的 __cause__。"""
    if isinstance(error, ResponseTooLargeError):
        return TOO_LARGE
    if isinstance(error, httpx2.ProxyError):
        return PROXY_DENIED
    if isinstance(error, _PRE_SEND_ERRORS):
        tls = "SSL" in str(error) or "CERTIFICATE" in str(error).upper()
        reason = "TLS 握手或证书校验失败" if tls else f"连不上服务（{type(error).__name__}）"
        return replace(_failed("connection", reason), pre_send=True)
    if isinstance(error, httpx2.TimeoutException):
        return TIMEOUT
    return _failed("connection", f"连接中断（{type(error).__name__}）")


def _from_closed(error: ConnectionClosedError, probe: CallProbe | None) -> CallFailure:
    cause = error.__cause__
    if cause is not None:
        return _from_transport(cause)
    if probe is not None and probe.server_failed():
        return _failed("server", "服务出错（HTTP 5xx）")
    return _failed("connection", "连接中断")


def _fixed_by_code(code: int, text: str) -> CallFailure | None:
    """只看错误码就能定的几种。"""
    if code == mcp_types.REQUEST_TIMEOUT:
        return TIMEOUT
    if code == mcp_types.CONNECTION_CLOSED and _SSE_LIMIT_MARKER in text:
        return TOO_LARGE
    if code in _INPUT_CODES:
        return INPUT_REQUIRED
    if code == mcp_types.INVALID_REQUEST and text.startswith(_REDIRECT_MARKER):
        return _failed("protocol", "服务把请求重定向到了别的源，平台不跟随")
    return None


def _from_mcp(error: MCPError, probe: CallProbe | None) -> CallFailure:
    code = error.code
    text = _server_text(error)
    fixed = _fixed_by_code(code, text)
    if fixed is not None:
        return fixed
    if code in _RESYNC_CODES:
        return _failed("protocol", f"服务拒绝了请求（{code}）：{text}", resync=True)
    if code == mcp_types.INTERNAL_ERROR or (probe is not None and probe.server_failed()):
        return _failed("server", f"服务出错（{code}）：{text}")
    return _failed("protocol", f"服务返回错误（{code}）：{text}")


def _by_status(probe: CallProbe | None) -> CallFailure | None:
    if probe is None:
        return None
    if probe.too_large:
        return TOO_LARGE
    if probe.auth_failed():
        return _failed("auth", f"认证失败（HTTP {probe.last_error_status()}）")
    if probe.proxy_denied():
        return PROXY_DENIED
    return None


def _from_other(error: BaseException) -> CallFailure:
    if isinstance(error, ValidationError):
        return _failed("protocol", "服务的响应格式不对")
    if isinstance(error, httpx2.HTTPError):
        return _from_transport(error)
    if isinstance(error, OSError):
        return _failed("connection", f"连接失败（{type(error).__name__}）")
    return _failed("protocol", f"调用失败（{type(error).__name__}）")


def _by_type(error: BaseException, probe: CallProbe | None) -> CallFailure:
    """子类先判：RequestTimeoutError、SessionNotFoundError、ConnectionClosedError 都是 MCPError。"""
    if isinstance(error, TimeoutError | RequestTimeoutError):
        return TIMEOUT
    if isinstance(error, InputRequiredRoundsExceededError):
        return INPUT_REQUIRED
    if isinstance(error, SessionNotFoundError):
        return _failed("connection", "服务的会话失效，重建后仍失败")
    if isinstance(error, ConnectionClosedError):
        return _from_closed(error, probe)
    if isinstance(error, MCPError):
        return _from_mcp(error, probe)
    return _from_other(error)


def classify_error(exc: BaseException, probe: CallProbe | None) -> CallFailure:
    """把调用或连接时的异常归到 4.5 表里的一行。程序错误也归成 TOOL_FAILED（protocol），
    由调用方决定要不要另记日志。"""
    error = unwrap_error(exc)
    if isinstance(error, TimeoutError):
        return TIMEOUT
    by_status = _by_status(probe)
    if by_status is not None:
        return by_status
    return _by_type(error, probe)
