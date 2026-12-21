"""OCR 阶段测试的公共件：可编排的模型中心替身、按页回显的 OCR 结果、直接造 OCR 阶段的文档。

- ScriptedOcrHub：在 FakeModelHub 上加了按次注入的提交、轮询异常，按上游作业号判失败，
  每个作业的费用，以及轮询时的回调（模拟租约被别人拿走）。
- echo_pdf_pages：读子 PDF 每页的文本层，按页回一组版面块（标题、正文、图注，外加该丢掉的
  页眉、页脚、图片），测试据此核对页映射和合并顺序。
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

import pypdfium2 as pdfium
from sqlalchemy import func

from app.core.config import Settings
from app.core.storage import parsed_local_key
from app.knowledge.enums import DocumentStage
from app.knowledge.ingest.parsing import ParsedDocument, dump_blocks
from app.knowledge.tables import DocumentTable
from app.model_hub.domain import (
    AsyncJobStatus,
    DocumentParseJobHandle,
    DocumentParseJobRequest,
    DocumentParseJobResult,
    LayoutKind,
    ParsedLayoutBlock,
)
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.knowledge_ingest_support import (
    DIMS,
    IngestHarness,
    make_harness,
    seed_upload,
    update_rows,
)

OCR_MODEL = "paddle-vl-parser"
UPSTREAM_SECRET = "上游原文 task_error：bucket=secret-bucket"


def pdf_page_texts(data: bytes) -> list[str]:
    with closing(pdfium.PdfDocument(data)) as pdf:
        texts: list[str] = []
        for index in range(len(pdf)):
            with closing(pdf[index]) as page, closing(page.get_textpage()) as textpage:
                texts.append(str(textpage.get_text_bounded()).strip())
        return texts


def echo_pdf_pages(request: DocumentParseJobRequest) -> tuple[ParsedLayoutBlock, ...]:
    """每页：标题、正文、图注保留；页眉、页脚、图片应被丢掉。"""
    blocks: list[ParsedLayoutBlock] = []
    for index, text in enumerate(pdf_page_texts(request.file_bytes)):
        blocks += [
            ParsedLayoutBlock(index, LayoutKind.HEADER, "running header"),
            ParsedLayoutBlock(index, LayoutKind.TITLE, f"Title {text}", level=2),
            ParsedLayoutBlock(index, LayoutKind.TEXT, f"OCR body of {text} recognized."),
            ParsedLayoutBlock(index, LayoutKind.IMAGE, ""),
            ParsedLayoutBlock(index, LayoutKind.CAPTION, f"Figure of {text}"),
            ParsedLayoutBlock(index, LayoutKind.FOOTER, "page footer"),
        ]
    return tuple(blocks)


def echo_image(request: DocumentParseJobRequest) -> tuple[ParsedLayoutBlock, ...]:
    return (ParsedLayoutBlock(0, LayoutKind.TEXT, f"Image text from {request.filename}."),)


@dataclass
class ScriptedOcrHub(FakeModelHub):
    """submit_errors、poll_errors 按调用序号（从 1 开始）抛；failed_jobs 是要判失败的上游作业号。"""

    submit_errors: dict[int, Exception] = field(default_factory=dict)
    poll_errors: dict[int, Exception] = field(default_factory=dict)
    failed_jobs: set[str] = field(default_factory=set)
    job_cost: float = 0.0
    model_name: str = OCR_MODEL
    on_poll: Callable[[DocumentParseJobHandle], Awaitable[None]] | None = None
    submit_calls: int = 0
    poll_calls: int = 0

    async def submit_document_parse_job(
        self, request: DocumentParseJobRequest
    ) -> DocumentParseJobHandle:
        self.submit_calls += 1
        error = self.submit_errors.get(self.submit_calls)
        if error is not None:
            raise error
        handle = await super().submit_document_parse_job(request)
        return replace(handle, model_name=self.model_name)

    async def poll_document_parse_job(
        self, handle: DocumentParseJobHandle
    ) -> DocumentParseJobResult:
        self.poll_calls += 1
        if self.on_poll is not None:
            await self.on_poll(handle)
        error = self.poll_errors.get(self.poll_calls)
        if error is not None:
            raise error
        if handle.upstream_job_id in self.failed_jobs:
            failed = replace(
                handle,
                status=AsyncJobStatus.FAILED,
                error_code="DOC_PARSE_TASK_FAILED",
                error_detail=UPSTREAM_SECRET,
                cost_cny=self.job_cost,
            )
            return DocumentParseJobResult(handle=failed)
        result = await super().poll_document_parse_job(handle)
        if result.handle.status is AsyncJobStatus.SUCCEEDED:
            return replace(result, handle=replace(result.handle, cost_cny=self.job_cost))
        return result

    def submitted_pages(self) -> list[list[str]]:
        """每次成功提交的子文件里各页的文本层（图片为空列表）。"""
        return [
            pdf_page_texts(request.file_bytes) if request.filename.endswith(".pdf") else []
            for request in self.parse_submissions
        ]


def ocr_harness(
    settings: Settings, factory: Any, *, hub: ScriptedOcrHub | None = None, **overrides: Any
) -> IngestHarness:
    """overrides 覆盖 knowledge_* 配置，如 knowledge_ocr_pages_per_job=1。"""
    scripted = hub or ScriptedOcrHub(ocr_handler=echo_pdf_pages)
    scripted.add_space(1, dims=DIMS)
    return make_harness(settings.model_copy(update=overrides), factory, hub=scripted)


async def seed_ocr_document(
    harness: IngestHarness,
    data: bytes,
    local: ParsedDocument,
    *,
    kb_id: uuid.UUID,
    name: str,
    report: dict[str, Any] | None = None,
    **fields: Any,
) -> uuid.UUID:
    """跳过解析：直接造一个停在 ocr 阶段的文档，原文件和 local.json 都已就位。"""
    parse_report = {"plugin": "pdf", "ocr_whole_file": False, "warnings": [], **(report or {})}
    _, document_id = await seed_upload(
        harness,
        data,
        kb_id=kb_id,
        name=name,
        stage=DocumentStage.OCR,
        page_count=local.page_count,
        **fields,
    )
    await update_rows(harness.factory, DocumentTable, [document_id], parse_report=parse_report)
    key = parsed_local_key(str(document_id))
    harness.storage.upload(key, dump_blocks(local, parse_report), "application/json")
    return document_id


async def end_hold(harness: IngestHarness, document_id: uuid.UUID) -> None:
    """轮询等待期的租约保留到了：测试里不真等，直接把 lease_until 改到过去。"""
    past = func.now() - timedelta(seconds=1)
    await update_rows(harness.factory, DocumentTable, [document_id], lease_until=past)


def sent_names(harness: IngestHarness) -> list[str]:
    return [task.name for task in harness.queue.take()]


def page_numbers(blocks: Sequence[Any]) -> list[int | None]:
    return [block.page for block in blocks]
