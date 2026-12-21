"""OCR 阶段调模型中心的文档解析作业：提交、轮询与错误分类（docs/design/knowledge-v1.md 第 4.5 节）。

- 网关因驻留级别或没有可用候选而拒绝（规划阶段就拒绝，不发请求）：GatewayRejectedError，
  由 OCR 阶段按「OCR 不可用」收尾（第 4.4 节）。
- 上游 429、503、504、凭据额度用尽可重试：TransientStageError；其余：StageFailure(OCR_FAILED)。
- 提交失败但请求可能已送达上游（request_possibly_sent）：上游可能已经建了作业，自动重提会重复扣费，
  直接 OCR_FAILED，由人决定是否重试。
- error_detail 只放平台自己写的标题和错误码；异常的 detail、upstream_detail 可能带上游原文，
  不写进文档行。
"""

from __future__ import annotations

from app.core.errors import AppError
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.stages import StageFailure, TransientStageError
from app.knowledge.runtime import KnowledgeWorkerContext
from app.model_hub.domain import (
    DocumentParseJobHandle,
    DocumentParseJobRequest,
    DocumentParseJobResult,
    ModelGatewayError,
    SovereigntyViolationError,
)

__all__ = [
    "NO_ROUTE_REASON",
    "REJECTION_CODES",
    "GatewayRejectedError",
    "is_retryable_ocr_error",
    "poll_failure",
    "poll_job",
    "submit_failure",
    "submit_job",
]

REJECTION_CODES = frozenset(
    {
        "MODEL_DATA_SOVEREIGNTY_VIOLATION",  # 驻留级别越界（外发开关关着、路由里只有云端模型）
        "DOC_PARSE_JOB_UNSUPPORTED",  # 路由下的候选都不支持文档解析作业
        "MODEL_NOT_FOUND_OR_DISABLED",  # 配置的 OCR 模型不存在或已停用
        "MODEL_ROUTE_DISABLED",  # 路由别名已停用
    }
)
# 知识库和配置里都没有 OCR 路由（解析之后被改掉了），同样按「OCR 不可用」收尾
NO_ROUTE_REASON = "OCR_ROUTE_MISSING"
_RETRYABLE_STATUS = frozenset({429, 503, 504})
_RETRYABLE_CODES = frozenset({"MODEL_CREDENTIAL_EXHAUSTED"})
_UNCONFIRMED = "提交 OCR 作业后没有收到上游确认，为免重复扣费没有自动重提，可手动重试"


class GatewayRejectedError(Exception):
    """提交被网关拒绝：code 是原因码，写进警告 ocr_rejected:<code>。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def is_retryable_ocr_error(exc: AppError) -> bool:
    """限流、上游暂不可用、超时、凭据额度用尽（冷却后会恢复）可重试；其余重试也没用。"""
    return exc.status_code in _RETRYABLE_STATUS or exc.code in _RETRYABLE_CODES


def _brief(exc: AppError) -> str:
    return f"{exc.title}（{exc.code}）"


def submit_failure(exc: AppError) -> Exception:
    if isinstance(exc, SovereigntyViolationError) or exc.code in REJECTION_CODES:
        return GatewayRejectedError(exc.code)
    if isinstance(exc, ModelGatewayError) and exc.request_possibly_sent:
        return StageFailure(DocumentErrorCode.OCR_FAILED, f"{_UNCONFIRMED}：{_brief(exc)}")
    detail = "提交 OCR 作业失败：" + _brief(exc)
    if is_retryable_ocr_error(exc):
        return TransientStageError(DocumentErrorCode.OCR_FAILED, detail)
    return StageFailure(DocumentErrorCode.OCR_FAILED, detail)


def poll_failure(exc: AppError) -> Exception:
    detail = "查询 OCR 作业失败：" + _brief(exc)
    if is_retryable_ocr_error(exc):
        return TransientStageError(DocumentErrorCode.OCR_FAILED, detail)
    return StageFailure(DocumentErrorCode.OCR_FAILED, detail)


async def submit_job(
    ctx: KnowledgeWorkerContext, request: DocumentParseJobRequest
) -> DocumentParseJobHandle:
    async with ctx.session_factory() as session:
        try:
            return await ctx.model_hub(session).submit_document_parse_job(request)
        except AppError as exc:
            raise submit_failure(exc) from exc
        except TimeoutError as exc:
            raise StageFailure(DocumentErrorCode.OCR_FAILED, _UNCONFIRMED) from exc


async def poll_job(
    ctx: KnowledgeWorkerContext, handle: DocumentParseJobHandle
) -> DocumentParseJobResult:
    async with ctx.session_factory() as session:
        try:
            return await ctx.model_hub(session).poll_document_parse_job(handle)
        except AppError as exc:
            raise poll_failure(exc) from exc
        except TimeoutError as exc:
            raise TransientStageError(DocumentErrorCode.OCR_FAILED, "查询 OCR 作业超时") from exc
