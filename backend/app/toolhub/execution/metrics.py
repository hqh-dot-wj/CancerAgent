"""执行侧的指标（docs/design/toolhub-v1.md 第 10 节，归 B2）。

ap_tool_executions_total 是 core 已有的计数（TelemetryManager.tool_executions_total），tool_type 是
工具的类型（mcp、function、skill）或 http（HTTP 请求节点）；其余的注册在同一个 registry 上，每个
TelemetryManager 只注册一次（api、worker、测试里可能有多个 ToolhubService 共用一个）。同步相关的
ap_toolhub_sync_total、ap_toolhub_operation_changes_total 归 B1。
函数工具（从仓库装的函数包也算）的调用另记 executor 的耗时和错误码（executor-v1.md 10.8）：
ap_toolhub_executor_duration_seconds、ap_toolhub_executor_errors_total，
错误码是 executor 的（5.7），不认识的记成 OTHER。
没有 TelemetryManager 时（worker 现在不传）全部不记。
"""

from __future__ import annotations

import weakref

from prometheus_client import Counter, Histogram

from app.core.telemetry import TelemetryManager
from app.toolhub.enums import ToolType
from app.toolhub.executor.errors import ExecutorCode

__all__ = ["OTHER_EXECUTOR_CODE", "ExecutionMetrics", "status_class"]

_DURATION_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0)
_EXECUTOR_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0)
_STATUS_CLASS_DIVISOR = 100
# executor 回的错误码是一个字符串：只认 5.7 的那些，别的并成一个，标签数量不会失控
OTHER_EXECUTOR_CODE = "OTHER"
_KNOWN_EXECUTOR_CODES = frozenset(code.value for code in ExecutorCode)


def status_class(status_code: int | None) -> str:
    """2xx、3xx…；没有响应时为 none。"""
    if status_code is None:
        return "none"
    return f"{status_code // _STATUS_CLASS_DIVISOR}xx"


class _Registered:
    def __init__(self, telemetry: TelemetryManager) -> None:
        registry = telemetry.registry
        self.call_duration = Histogram(
            "ap_toolhub_call_duration_seconds",
            "工具操作调用耗时（秒）",
            labelnames=("tool_id", "status"),
            buckets=_DURATION_BUCKETS,
            registry=registry,
        )
        self.call_errors = Counter(
            "ap_toolhub_call_errors_total",
            "工具操作调用失败次数",
            labelnames=("tool_id", "error_code"),
            registry=registry,
        )
        self.egress_blocked = Counter(
            "ap_toolhub_egress_blocked_total",
            "出网地址被拦下的次数",
            labelnames=("reason",),
            registry=registry,
        )
        self.http_requests = Counter(
            "ap_toolhub_http_requests_total",
            "HTTP 请求节点发出的请求",
            labelnames=("rule_id", "status_class"),
            registry=registry,
        )
        self.rate_limited = Counter(
            "ap_toolhub_rate_limited_total",
            "被限流的调用（scope：tool、binding）",
            labelnames=("scope",),
            registry=registry,
        )
        self.executor_duration = Histogram(
            "ap_toolhub_executor_duration_seconds",
            "函数工具在 executor 里的执行耗时（秒），优先取 executor 自己量的",
            labelnames=("tool_id", "status"),
            buckets=_EXECUTOR_BUCKETS,
            registry=registry,
        )
        self.executor_errors = Counter(
            "ap_toolhub_executor_errors_total",
            "函数工具执行失败的次数，按 executor 的错误码",
            labelnames=("tool_id", "error_code"),
            registry=registry,
        )


_REGISTERED: weakref.WeakKeyDictionary[TelemetryManager, _Registered] = weakref.WeakKeyDictionary()


class ExecutionMetrics:
    """记指标的入口；telemetry 为 None 时什么都不做。"""

    def __init__(self, telemetry: TelemetryManager | None) -> None:
        self._telemetry = telemetry
        self._metrics: _Registered | None = None
        if telemetry is not None:
            self._metrics = _REGISTERED.get(telemetry)
            if self._metrics is None:
                self._metrics = _Registered(telemetry)
                _REGISTERED[telemetry] = self._metrics

    def tool_call(
        self,
        tool_id: str,
        status: str,
        error_code: str | None,
        seconds: float,
        *,
        tool_type: str = ToolType.MCP.value,
    ) -> None:
        if self._telemetry is None or self._metrics is None:
            return
        self._telemetry.tool_executions_total.labels(tool_type=tool_type, status=status).inc()
        self._metrics.call_duration.labels(tool_id=tool_id, status=status).observe(seconds)
        if error_code is not None:
            self._metrics.call_errors.labels(tool_id=tool_id, error_code=error_code).inc()

    def executor_call(
        self, tool_id: str, status: str, error_code: str | None, seconds: float
    ) -> None:
        """函数工具的一次执行：executor 的耗时和错误码（executor-v1.md 10.8）。"""
        if self._metrics is None:
            return
        self._metrics.executor_duration.labels(tool_id=tool_id, status=status).observe(seconds)
        if error_code is not None:
            code = error_code if error_code in _KNOWN_EXECUTOR_CODES else OTHER_EXECUTOR_CODE
            self._metrics.executor_errors.labels(tool_id=tool_id, error_code=code).inc()

    def http_call(self, rule_id: str | None, status: str, status_code: int | None) -> None:
        if self._telemetry is None or self._metrics is None:
            return
        self._telemetry.tool_executions_total.labels(tool_type="http", status=status).inc()
        if rule_id is not None:
            labels = {"rule_id": rule_id, "status_class": status_class(status_code)}
            self._metrics.http_requests.labels(**labels).inc()

    def egress_blocked(self, reason: str) -> None:
        if self._metrics is not None:
            self._metrics.egress_blocked.labels(reason=reason).inc()

    def rate_limited(self, scope: str) -> None:
        if self._metrics is not None:
            self._metrics.rate_limited.labels(scope=scope).inc()
