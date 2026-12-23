"""OpenTelemetry 链路追踪初始化、集中式 GenAI 属性映射与 Prometheus 指标底座。

对齐 docs/architecture.md 第 13.1 节与第 17 章：
- OpenTelemetry 的 GenAI 语义约定仍在演进，所有 GenAI 属性键集中在一处映射，便于后续统一调整；
- OTLP 导出支持对接 Jaeger / Langfuse v4 / OTel Collector；
- Prometheus 指标覆盖 HTTP 流量、Token 用量与工具执行指标。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)

from app.core.config import Settings

logger = logging.getLogger("app.telemetry")

# 抓取前更新一组指标最多等这么久：数据库卡住时，别的指标照常导出
SCRAPE_REFRESH_SECONDS = 5.0

# 集中式 GenAI 语义约定映射单点（后续规范调整只改此字典）
GENAI_ATTR_KEYS: dict[str, str] = {
    "system": "gen_ai.system",
    "request_model": "gen_ai.request.model",
    "response_model": "gen_ai.response.model",
    "input_tokens": "gen_ai.usage.input_tokens",
    "output_tokens": "gen_ai.usage.output_tokens",
    "agent_id": "agent_platform.agent.id",
    "agent_version_id": "agent_platform.agent.version_id",
    "run_id": "agent_platform.run.id",
    "department_id": "agent_platform.department.id",
}


def build_genai_span_attributes(
    *,
    provider: str,
    request_model: str,
    response_model: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    agent_id: str | None = None,
    agent_version_id: str | None = None,
    run_id: str | None = None,
    department_id: str | None = None,
) -> dict[str, str | int | float | bool]:
    """统一构造 GenAI Span 属性字典，避免在业务代码各处散落硬编码属性名。"""
    attrs: dict[str, str | int | float | bool] = {
        GENAI_ATTR_KEYS["system"]: provider,
        GENAI_ATTR_KEYS["request_model"]: request_model,
    }
    if response_model is not None:
        attrs[GENAI_ATTR_KEYS["response_model"]] = response_model
    if input_tokens is not None:
        attrs[GENAI_ATTR_KEYS["input_tokens"]] = input_tokens
    if output_tokens is not None:
        attrs[GENAI_ATTR_KEYS["output_tokens"]] = output_tokens
    if agent_id is not None:
        attrs[GENAI_ATTR_KEYS["agent_id"]] = agent_id
    if agent_version_id is not None:
        attrs[GENAI_ATTR_KEYS["agent_version_id"]] = agent_version_id
    if run_id is not None:
        attrs[GENAI_ATTR_KEYS["run_id"]] = run_id
    if department_id is not None:
        attrs[GENAI_ATTR_KEYS["department_id"]] = department_id
    return attrs


# 计量流水与 ap_llm_calls_total 共用的状态取值
LLM_CALL_OK = "ok"
LLM_CALL_ERROR = "error"


@dataclass(frozen=True, slots=True)
class LlmCallMetric:
    """一次上游调用的指标：provider 取预设键，model 取上游模型名，和 Token 计数的标签一致。"""

    provider: str
    model: str
    status: str
    input_tokens: int = 0
    output_tokens: int = 0


class TelemetryManager:
    """统一管理 OpenTelemetry TracerProvider 与 Prometheus 指标注册表。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._tracer_provider: TracerProvider | None = None
        self._refreshers: list[Callable[[], Awaitable[None]]] = []
        self.registry = CollectorRegistry(auto_describe=True)

        self.http_requests_total = Counter(
            "ap_http_requests_total",
            "HTTP 请求总数",
            labelnames=("method", "path", "status"),
            registry=self.registry,
        )
        self.http_request_duration_seconds = Histogram(
            "ap_http_request_duration_seconds",
            "HTTP 请求处理耗时（秒）",
            labelnames=("method", "path"),
            buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 15.0),
            registry=self.registry,
        )
        self.llm_tokens_total = Counter(
            "ap_llm_tokens_total",
            "大模型 Token 消耗累计",
            labelnames=("provider", "model", "direction"),
            registry=self.registry,
        )
        self.llm_calls_total = Counter(
            "ap_llm_calls_total",
            "大模型上游调用次数（成功与失败）",
            labelnames=("provider", "model", "status"),
            registry=self.registry,
        )
        self.tool_executions_total = Counter(
            "ap_tool_executions_total",
            "工具调用次数统计",
            labelnames=("tool_type", "status"),
            registry=self.registry,
        )

    def record_llm_call(self, call: LlmCallMetric) -> None:
        """一次上游调用：调用次数成功、失败都计；Token 只计成功的，失败不进 Token 计数。"""
        self.llm_calls_total.labels(
            provider=call.provider, model=call.model, status=call.status
        ).inc()
        if call.status != LLM_CALL_OK:
            return
        for direction, tokens in (("input", call.input_tokens), ("output", call.output_tokens)):
            if tokens > 0:
                self.llm_tokens_total.labels(
                    provider=call.provider, model=call.model, direction=direction
                ).inc(tokens)

    def setup(self) -> None:
        if not self._settings.otel_enabled:
            return
        resource = Resource.create(
            {
                "service.name": self._settings.otel_service_name,
                "service.version": self._settings.app_version,
                "deployment.environment": self._settings.app_env,
            }
        )
        provider = TracerProvider(resource=resource)
        if self._settings.otel_exporter_otlp_endpoint:
            exporter = OTLPSpanExporter(endpoint=self._settings.otel_exporter_otlp_endpoint)
            provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        self._tracer_provider = provider

    def shutdown(self) -> None:
        if self._tracer_provider is not None:
            self._tracer_provider.shutdown()
            self._tracer_provider = None

    def refresh_on_scrape(self, refresh: Callable[[], Awaitable[None]]) -> None:
        """登记抓取时才更新的指标：worker 没有指标出口，它写进数据库的由 api 代为导出。"""
        self._refreshers.append(refresh)

    async def scrape(self) -> tuple[bytes, str]:
        """先更新登记的指标再导出；更新失败只记日志，这一组沿用上一次的值。"""
        for refresh in self._refreshers:
            try:
                async with asyncio.timeout(SCRAPE_REFRESH_SECONDS):
                    await refresh()
            except Exception:
                logger.warning("抓取前更新指标失败", exc_info=True)
        return self.render_prometheus_metrics()

    def render_prometheus_metrics(self) -> tuple[bytes, str]:
        return generate_latest(self.registry), CONTENT_TYPE_LATEST
