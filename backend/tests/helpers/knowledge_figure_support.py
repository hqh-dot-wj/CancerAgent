"""图片理解阶段测试的公共件：录制样式的模型回包、按图片排队回包的替身、直接造 figure 阶段的文档。

- 回包：截图、流程图、图表三类各一条，按通义千问 VL 的输出样式录的固定字符串，测试里回放、不联网；
  图表那条外面包了一层 ```json 代码块（有的模型即使要求 JSON 也会这样）。
- VisionScript：FakeModelHub.chat_handler，按请求里图片的字节取回包，元素可以是要抛的异常。
- seed_figure_document：跳过解析，直接放好 blocks.json v2 和处理好的图片，文档停在 figure 阶段。
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.core.config import Settings
from app.core.storage import parsed_blocks_key, parsed_figure_key, parsed_figures_key
from app.core.utils import sha256_hex
from app.knowledge.enums import DocumentStage, FigureMode
from app.knowledge.ingest.figures.state import FiguresFile, dump_figures, load_figures
from app.knowledge.ingest.parsing import Block, BlockKind, ParsedDocument, dump_blocks
from app.knowledge.tables import DocumentTable
from app.model_hub.domain import ChatRequest, ChatResponse, ImagePart, TextPart
from tests.helpers.knowledge_fakes import FakeModelHub, chat_response
from tests.helpers.knowledge_ingest_support import (
    DIMS,
    IngestHarness,
    create_kb,
    make_harness,
    seed_upload,
    update_rows,
)
from tests.helpers.knowledge_parsing_samples import JPEG, PNG

VISION_ROUTE = "@vision"
VISION_MODEL = "qwen-vl-max"
TOKENS_IN = 812
TOKENS_OUT = 260
COST_CNY = 0.0024
UPSTREAM_SECRET = "上游原文：request_id=secret-123 bucket=secret-bucket"

SCREENSHOT_REPLY = json.dumps(
    {
        "kind": "text",
        "title": "下载目录的文件列表",
        "content": "| 名称 | 修改日期 | 大小 |\n| --- | --- | --- |\n"
        "| 季度报告.pdf | 2026-12-01 | 2.3 MB |\n"
        "| 对标账号清单.xlsx | 2026-11-28 | 48 KB |",
    },
    ensure_ascii=False,
)
DIAGRAM_REPLY = json.dumps(
    {
        "kind": "diagram",
        "title": "公文发文流程",
        "content": "1. 拟稿人在草稿箱新建公文，填写标题和正文。\n"
        "2. 提交部门负责人审核；不通过退回拟稿人修改。\n"
        "3. 审核通过后由办公室编号、盖章。\n"
        "4. 分发到各收文单位。",
    },
    ensure_ascii=False,
)
CHART_REPLY = (
    "```json\n"
    + json.dumps(
        {
            "kind": "chart",
            "title": "2022–2025 年营收",
            "content": "| 年份 | 营收（亿元） |\n| --- | --- |\n| 2022 | 约 12 |\n"
            "| 2023 | 约 15 |\n| 2024 | 约 19 |\n| 2025 | 约 24 |\n\n"
            "营收逐年增长，2025 年约为 2022 年的两倍。",
        },
        ensure_ascii=False,
    )
    + "\n```"
)


def figure_image(label: str, *, jpeg: bool = False) -> tuple[str, bytes]:
    """一张处理好的图：(原始字节的 sha256, 存进对象存储的 PNG 或 JPEG 字节)。"""
    digest = sha256_hex(f"原图:{label}")
    return digest, (JPEG if jpeg else PNG) + label.encode("utf-8")


def figure_block(digest: str, *, page: int | None = None) -> Block:
    return Block(BlockKind.FIGURE, "", page=page, figure=digest)


def image_parts(request: ChatRequest) -> list[ImagePart]:
    return [part for msg in request.messages for part in msg.parts if isinstance(part, ImagePart)]


def image_of(request: ChatRequest) -> bytes:
    [image] = image_parts(request)
    return base64.b64decode(image.base64_data or "")


def user_text_of(request: ChatRequest) -> str:
    [user] = [msg for msg in request.messages if msg.role == "user"]
    return "".join(part.text for part in user.parts if isinstance(part, TextPart))


@dataclass
class VisionScript:
    """按图片字节排队的回包：每调用一次取一个，只剩一个时一直用它；没登记的图回 default。"""

    replies: dict[bytes, list[str | Exception]] = field(default_factory=dict)
    default: str | None = None
    model: str = VISION_MODEL

    def __call__(self, request: ChatRequest) -> ChatResponse:
        queue = self.replies.get(image_of(request))
        if queue is None:
            assert self.default is not None, "这张图没有登记回包"
            queue = [self.default]
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, Exception):
            raise reply
        return chat_response(
            reply, model=self.model, tokens_in=TOKENS_IN, tokens_out=TOKENS_OUT, cost_cny=COST_CNY
        )


def calls_for(hub: FakeModelHub, image: bytes) -> int:
    return sum(1 for request in hub.chat_calls if image_of(request) == image)


def figure_harness(
    settings: Settings, factory: Any, script: VisionScript, **overrides: Any
) -> IngestHarness:
    """overrides 覆盖 knowledge_* 配置，如 knowledge_figure_concurrency=1。"""
    hub = FakeModelHub(chat_handler=script)
    hub.add_space(1, dims=DIMS)
    return make_harness(settings.model_copy(update=overrides), factory, hub=hub)


async def create_figure_kb(harness: IngestHarness, **fields: Any) -> uuid.UUID:
    """默认开了图片理解：允许外发、模型填 VISION_ROUTE。"""
    defaults: dict[str, Any] = {
        "figure_mode": FigureMode.DESCRIBE.value,
        "allow_external_parse": True,
        "figure_model_or_route": VISION_ROUTE,
    }
    return await create_kb(harness, **(defaults | fields))


def figures_stats(count: int) -> dict[str, Any]:
    """解析阶段写的 parse_report.figures：count 处图都有内容。"""
    return {"found": count, "content": count, "filtered": {}, "unreadable": {}}


def store_parsed_blocks(
    harness: IngestHarness,
    document_id: uuid.UUID,
    blocks: Sequence[Block],
    report: Mapping[str, Any] | None = None,
) -> bytes:
    raw = dump_blocks(ParsedDocument(blocks=tuple(blocks), page_count=None), report)
    harness.storage.upload(parsed_blocks_key(str(document_id)), raw, "application/json")
    return raw


async def seed_figure_document(
    harness: IngestHarness,
    blocks: Sequence[Block],
    images: Mapping[str, bytes],
    *,
    kb_id: uuid.UUID,
) -> uuid.UUID:
    """跳过解析：直接造一个停在 figure 阶段的文档，blocks.json 和处理好的图片都已就位。"""
    count = sum(1 for block in blocks if block.kind is BlockKind.FIGURE)
    report = {"plugin": "markdown", "warnings": [], "figures": figures_stats(count)}
    _, document_id = await seed_upload(
        harness, uuid.uuid4().bytes, kb_id=kb_id, name="手册.md", stage=DocumentStage.FIGURE
    )
    await update_rows(harness.factory, DocumentTable, [document_id], parse_report=report)
    store_parsed_blocks(harness, document_id, blocks, report)
    for digest, data in images.items():
        harness.storage.upload(parsed_figure_key(str(document_id), digest), data, "image/png")
    return document_id


def stored_figures(harness: IngestHarness, document_id: uuid.UUID) -> FiguresFile:
    return load_figures(harness.storage.objects[parsed_figures_key(str(document_id))].data)


def raw_figures(harness: IngestHarness, document_id: uuid.UUID) -> str:
    return harness.storage.objects[parsed_figures_key(str(document_id))].data.decode("utf-8")


def put_figures(harness: IngestHarness, document_id: uuid.UUID, figures: FiguresFile) -> None:
    key = parsed_figures_key(str(document_id))
    harness.storage.upload(key, dump_figures(figures), "application/json")
