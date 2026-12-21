"""文档解析异步作业的驱动端口与原始状态（提交拿上游作业号，轮询拿状态与版面块）。

base.py 已超过 500 行，作业型文档解析的端口单独放这里，供注册表与 doc_jobs 编排引用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from app.model_hub.adapters.base import UpstreamConnection
from app.model_hub.domain.enums import AsyncJobStatus
from app.model_hub.domain.ir import TokenUsage
from app.model_hub.domain.multimodal_ir import DocumentParseJobRequest, ParsedLayoutBlock

__all__ = ["DocumentParseJobProtocolDriver", "RawDocParseJobState"]


@dataclass(frozen=True, slots=True)
class RawDocParseJobState:
    """驱动返回的作业状态，未附加路由与计费信息。"""

    status: AsyncJobStatus
    upstream_job_id: str | None = None
    blocks: tuple[ParsedLayoutBlock, ...] = ()
    page_count: int | None = None
    error_code: str | None = None
    error_detail: str | None = None
    # 只有上游确认计费（成功，或成功但结果不可用）时才有页数
    usage: TokenUsage = field(default_factory=TokenUsage)


class DocumentParseJobProtocolDriver(Protocol):
    async def submit(
        self,
        conn: UpstreamConnection,
        request: DocumentParseJobRequest,
    ) -> RawDocParseJobState: ...

    async def poll(
        self,
        conn: UpstreamConnection,
        upstream_job_id: str,
    ) -> RawDocParseJobState: ...
