"""一张图调用一次的结果与网关错误分类（docs/design/knowledge-figures-v1.md 第 5.3 节）。

和 OCR 不同，单张图失败不让文档失败：

- 可重试：上游 429、5xx（含连接失败、超时）、凭据额度用尽（冷却后会恢复）。描述便宜、可以重复调，
  请求可能已经送达上游（request_possibly_sent）也照样重试；
- 网关拒绝（规划阶段就拒绝，不发请求）：驻留越界、模型不存在或停用、路由停用、模型不能看图。
  路由引擎找不到满足驻留与能力要求的候选时也报驻留越界。换一张图结果一样，本轮整体跳过；
- 其余错误：这张图记 failed。

error 只放错误码：异常的 detail、upstream_detail 可能带上游原文，不写进 figures.json 和告警。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.errors import AppError
from app.knowledge.ingest.figures.prompt import parse_output
from app.knowledge.ingest.figures.state import DescriptionKind
from app.model_hub.domain import ChatResponse

__all__ = [
    "CALL_ERROR",
    "CALL_TIMEOUT",
    "EMPTY_OUTPUT",
    "IMAGE_INVALID",
    "IMAGE_MISSING",
    "IMAGE_UNAVAILABLE",
    "REJECTION_CODES",
    "Described",
    "Failed",
    "Outcome",
    "Rejected",
    "classify_error",
    "is_retryable_error",
    "response_outcome",
]

REJECTION_CODES = frozenset(
    {
        "MODEL_DATA_SOVEREIGNTY_VIOLATION",  # 驻留越界；没有满足驻留与能力要求的候选也报它
        "MODEL_NOT_FOUND_OR_DISABLED",  # 模型不存在或已停用
        "MODEL_ROUTE_DISABLED",  # 路由别名已停用
        "MODEL_CAPABILITY_UNSUPPORTED",  # 模型不能看图，也没有可用的视觉升级模型
        "MODEL_UPSTREAM_MODEL_NOT_FOUND",  # 上游没有这个模型（已下线或改名），每张图都会一样失败
    }
)
_RETRYABLE_CODES = frozenset({"MODEL_CREDENTIAL_EXHAUSTED"})
# 以 502 报出、但重试也没用的：密钥无效要人去改配置
_PERMANENT_CODES = frozenset({"MODEL_AUTH_INVALID"})
_TOO_MANY_REQUESTS = 429
_SERVER_ERROR = 500
_SERVER_ERROR_END = 600

# 平台自己的错误码（不是模型中心报的）
IMAGE_MISSING = "FIGURE_IMAGE_MISSING"  # 处理好的图片不在对象存储里
IMAGE_INVALID = "FIGURE_IMAGE_INVALID"  # 不是 PNG、JPEG，或摘要不合法
IMAGE_UNAVAILABLE = "FIGURE_IMAGE_UNAVAILABLE"  # 读图片时对象存储暂时不可用，可重试
CALL_TIMEOUT = "FIGURE_CALL_TIMEOUT"  # 调用超时，可重试
CALL_ERROR = "FIGURE_CALL_ERROR"  # 意外的异常，可重试（重试次数有上限）
EMPTY_OUTPUT = "FIGURE_EMPTY_OUTPUT"  # 模型没有给出任何内容


@dataclass(frozen=True, slots=True)
class Described:
    kind: DescriptionKind
    title: str
    content: str
    model: str | None  # 实际命中的模型名（route_trace）
    tokens_in: int = 0
    tokens_out: int = 0
    cost_cny: float = 0.0


@dataclass(frozen=True, slots=True)
class Failed:
    error: str  # 错误码
    retryable: bool = False
    # 调通了但结果不能用（如输出为空）时也要记下花费
    tokens_in: int = 0
    tokens_out: int = 0
    cost_cny: float = 0.0


@dataclass(frozen=True, slots=True)
class Rejected:
    code: str  # 网关的原因码，写进告警 figures_rejected:<code>


type Outcome = Described | Failed | Rejected


def is_retryable_error(exc: AppError) -> bool:
    if exc.code in _PERMANENT_CODES:
        return False
    if exc.code in _RETRYABLE_CODES or exc.status_code == _TOO_MANY_REQUESTS:
        return True
    return _SERVER_ERROR <= exc.status_code < _SERVER_ERROR_END


def classify_error(exc: AppError) -> Failed | Rejected:
    if exc.code in REJECTION_CODES:
        return Rejected(exc.code)
    return Failed(exc.code, retryable=is_retryable_error(exc))


def response_outcome(response: ChatResponse) -> Described | Failed:
    """解析模型输出；除了装饰图，标题和正文都是空的算失败（重调结果也一样，不重试）。"""
    parsed = parse_output(response.text)
    tokens_in = response.usage.input_tokens
    tokens_out = response.usage.output_tokens
    if parsed.kind is not DescriptionKind.DECORATIVE and not (parsed.title or parsed.content):
        return Failed(
            EMPTY_OUTPUT, tokens_in=tokens_in, tokens_out=tokens_out, cost_cny=response.cost_cny
        )
    return Described(
        kind=parsed.kind,
        title=parsed.title,
        content=parsed.content,
        model=response.route_trace.resolved_model_name or None,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_cny=response.cost_cny,
    )
