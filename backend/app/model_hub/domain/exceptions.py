"""模型网关领域异常体系（严格映射至 RFC 9457 AppError，并携带重试/切 Key/升降级决策元数据）。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.core.errors import AppError


@dataclass(frozen=True, slots=True)
class FailedAttempt:
    """一次失败的尝试落在哪条渠道上：全部失败时，失败计量按最后一次尝试记供应商、模型和凭据。

    不需要凭据的供应商（自建）没有凭据可取，provider_id 为空，由计量按模型补上。
    """

    provider_id: str | None
    model_id: str
    credential_id: str | None


class CooldownScope(StrEnum):
    """冷却挡住什么：整把凭据，还是只挡这把凭据调出错的那个模型。"""

    # 鉴权失败、账户欠费：这把凭据调哪个模型都不行
    CREDENTIAL = "credential"
    # 上游按接口（模型）计 QPS 与额度：只挡这把凭据调这个模型
    MODEL = "model"


class ModelGatewayError(AppError):
    """模型网关统一异常基类，携带故障分类标志供四层自愈路由器判定。"""

    def __init__(
        self,
        *,
        status_code: int = 502,
        code: str = "MODEL_GATEWAY_ERROR",
        title: str = "模型调用失败",
        detail: str | None = None,
        upstream_detail: str | None = None,
        retryable_on_same_key: bool = False,
        switch_key_eligible: bool = False,
        fallback_model_eligible: bool = False,
        cooldown_seconds: float = 0.0,
        mark_key_invalid: bool = False,
        request_possibly_sent: bool = False,
        cooldown_scope: CooldownScope = CooldownScope.CREDENTIAL,
    ) -> None:
        super().__init__(
            status_code=status_code,
            code=code,
            title=title,
            detail=detail,
            error_type=f"https://agent-platform.internal/problems/{code.lower().replace('_', '-')}",
        )
        # upstream_detail 仅用于脱敏日志审计，绝不直接暴露给外部调用方
        self.upstream_detail = upstream_detail
        self.retryable_on_same_key = retryable_on_same_key
        self.switch_key_eligible = switch_key_eligible
        self.fallback_model_eligible = fallback_model_eligible
        self.cooldown_seconds = cooldown_seconds
        self.mark_key_invalid = mark_key_invalid
        self.request_possibly_sent = request_possibly_sent
        self.cooldown_scope = cooldown_scope
        # 执行内核每次尝试失败时填写（handle_cred_error）；选出候选之前就失败的为空
        self.attempt: FailedAttempt | None = None


class ModelRateLimitedError(ModelGatewayError):
    """429 速率或配额受限：短冷却这把 Key 调这个模型（模型级），优先切备用 Key 或降级备用模型。"""

    def __init__(
        self,
        detail: str,
        *,
        retry_after_seconds: float = 15.0,
        upstream_detail: str | None = None,
    ) -> None:
        super().__init__(
            status_code=429,
            code="MODEL_RATE_LIMITED",
            title="模型供应商请求限流",
            detail=detail,
            upstream_detail=upstream_detail,
            switch_key_eligible=True,
            fallback_model_eligible=True,
            cooldown_seconds=max(5.0, retry_after_seconds),
            request_possibly_sent=False,
            cooldown_scope=CooldownScope.MODEL,
        )


class LocalRateLimitedError(ModelRateLimitedError):
    """平台本地令牌桶不够：上游没有拒绝，不能因此冷却凭据。

    桶按（供应商，模型）计，换 Key 还是同一个桶，所以也不切 Key，只换候选模型；
    错误码仍是 MODEL_RATE_LIMITED，调用方照常稍后重试。
    """

    def __init__(self, detail: str, *, retry_after_seconds: float) -> None:
        super().__init__(detail, retry_after_seconds=retry_after_seconds)
        self.switch_key_eligible = False


class ModelCredentialError(ModelGatewayError):
    """401/402/403 密钥无效或账户欠费：长冷却摘除当前坏 Key，秒切备用 Key 或备用模型。

    默认凭据级；上游按接口计的额度用尽（如百度文档解析 17、19、282005）传模型级，只挡这个模型。
    """

    def __init__(
        self,
        detail: str,
        *,
        exhausted: bool = False,
        upstream_detail: str | None = None,
        cooldown_scope: CooldownScope = CooldownScope.CREDENTIAL,
    ) -> None:
        super().__init__(
            status_code=502,
            code="MODEL_CREDENTIAL_EXHAUSTED" if exhausted else "MODEL_AUTH_INVALID",
            title="模型凭据额度耗尽" if exhausted else "模型凭据鉴权失败",
            detail=detail,
            upstream_detail=upstream_detail,
            switch_key_eligible=True,
            fallback_model_eligible=True,
            cooldown_seconds=1800.0,
            mark_key_invalid=True,
            request_possibly_sent=False,
            cooldown_scope=cooldown_scope,
        )


class ModelUpstreamUnavailableError(ModelGatewayError):
    """上游 5xx / 连接失败 / TTFT 超时 / 自建并发满载：不误伤健康 Key，直接切节点或降级备用模型。"""

    def __init__(
        self,
        detail: str,
        *,
        code: str = "MODEL_UPSTREAM_UNAVAILABLE",
        upstream_detail: str | None = None,
        request_possibly_sent: bool = False,
    ) -> None:
        super().__init__(
            status_code=503,
            code=code,
            title="模型上游服务暂不可用",
            detail=detail,
            upstream_detail=upstream_detail,
            retryable_on_same_key=False,
            switch_key_eligible=False,
            fallback_model_eligible=True,
            request_possibly_sent=request_possibly_sent,
        )


# 上游说「没有这个模型」：百炼、OpenAI 是 404 + model_not_found，也有厂商用 400
_MODEL_MISSING_STATUS = frozenset({400, 404})
_MODEL_MISSING_KEYWORDS = (
    "model_not_found",
    "model not exist",
    "model does not exist",
    "model not found",
)


class UpstreamModelNotFoundError(ModelGatewayError):
    """上游没有这个模型（已下线、改了名或账号没开通）：重试没用，要人改模型配置。

    不怪凭据，不冷却也不切 Key；路由里还有别的候选模型时照常换下一个。
    """

    def __init__(self, detail: str, *, upstream_detail: str | None = None) -> None:
        super().__init__(
            code="MODEL_UPSTREAM_MODEL_NOT_FOUND",
            title="上游没有这个模型",
            detail=detail,
            upstream_detail=upstream_detail,
            fallback_model_eligible=True,
        )

    @staticmethod
    def matches(status_code: int, lowered_body: str) -> bool:
        return status_code in _MODEL_MISSING_STATUS and any(
            kw in lowered_body for kw in _MODEL_MISSING_KEYWORDS
        )


class ContextLengthExceededError(ModelGatewayError):
    """400 上下文超长：绝不惩罚当前 Key，仅触发“长窗口模型升级”或直接报错。"""

    def __init__(self, detail: str) -> None:
        super().__init__(
            status_code=400,
            code="MODEL_CONTEXT_LENGTH_EXCEEDED",
            title="输入内容超出模型上下文窗口上限",
            detail=detail,
            switch_key_eligible=False,
            fallback_model_eligible=False,
        )


class ContentFilteredError(ModelGatewayError):
    """内容被上游安全护栏拦截：属于内容问题，不惩罚 Key 也不切换模型绕过。"""

    def __init__(self, detail: str) -> None:
        super().__init__(
            status_code=400,
            code="MODEL_CONTENT_FILTERED",
            title="请求或生成内容触发安全策略拦截",
            detail=detail,
            switch_key_eligible=False,
            fallback_model_eligible=False,
        )


class SovereigntyViolationError(ModelGatewayError):
    """数据驻留主权守卫拦截（如不出域请求试图路由或降级到公有云/境外云）。"""

    def __init__(self, detail: str) -> None:
        super().__init__(
            status_code=403,
            code="MODEL_DATA_SOVEREIGNTY_VIOLATION",
            title="模型路由违反数据驻留合规边界",
            detail=detail,
        )


class EmbeddingDimensionMismatchError(ModelGatewayError):
    """上游返回向量维度与向量空间锁定维度不一致（Fail-Closed 阻断脏数据入库）。"""

    def __init__(self, *, expected: int, actual: int, model_name: str) -> None:
        super().__init__(
            status_code=502,
            code="EMBEDDING_DIMENSION_MISMATCH",
            title="向量维度与向量空间定义不一致",
            detail=f"模型 {model_name} 返回维度 {actual}，但向量空间锁定维度为 {expected}",
        )
