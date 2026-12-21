"""解析结果的块结构与 blocks.json 读写（docs/design/knowledge-v1.md 第 4.1 节）。

blocks.json 是分块的唯一输入；local.json（需要 OCR 时本地解析出的页）用同一格式。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

__all__ = [
    "BLOCKS_FORMAT_VERSION",
    "Block",
    "BlockKind",
    "FigureNote",
    "FigureSkip",
    "ParsedDocument",
    "dump_blocks",
    "load_blocks",
    "render_markdown",
]

BLOCKS_FORMAT_VERSION = 1
MAX_HEADING_LEVEL = 6


class BlockKind(StrEnum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE = "table"
    CODE = "code"
    FORMULA = "formula"
    CAPTION = "caption"


@dataclass(frozen=True, slots=True)
class Block:
    kind: BlockKind
    text: str  # 表格是 Markdown 表格文本，公式是 LaTeX
    level: int = 0  # 标题层级 1–6，其余为 0
    page: int | None = None  # 从 1 开始；没有页概念的格式为 None


class FigureSkip(StrEnum):
    """图片不用识别的原因（knowledge-figures-v1.md 第 4 节）。"""

    # 过滤掉的：装饰、重复一类，不算丢了信息
    SMALL = "small"  # 图标、圆点
    THIN = "thin"  # 分隔线、横幅
    BLANK = "blank"  # 纯色、空白
    REPEATED = "repeated"  # 同一张图出现在 3 处及以上：logo、页眉图
    # 没取到的：原处本该有一张图，但文件里拿不到图本身
    PLACEHOLDER = "placeholder"  # 网页懒加载留下的占位图，原图没保存下来
    LINKED = "linked"  # 远程链接、相对路径
    UNSUPPORTED = "unsupported"  # SVG、EMF 这类不是位图的格式
    BROKEN = "broken"  # 解不开
    TOO_LARGE = "too_large"  # 超过字节数或像素数上限
    OVER_LIMIT = "over_limit"  # 一份文档里的图太多，后面的不再检查


@dataclass(frozen=True, slots=True)
class FigureNote:
    """文档里出现的一处图片。同一张图出现几次就有几条。"""

    position: int  # 图片在第几个块之前（从 0 开始）：图片理解按它把描述插回原文
    page: int | None
    digest: str | None  # 图片原始字节的 sha256；没取到图时为 None
    skip: FigureSkip | None  # None 表示图里有内容，需要识别


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    blocks: tuple[Block, ...]
    page_count: int | None
    ocr_pages: tuple[int, ...] = ()  # 本地提取不出文字、需要 OCR 的页（从 1 开始）
    warnings: tuple[str, ...] = ()  # 机器可读的短码，如 "ocr_skipped_pages:3,7"
    figures: tuple[FigureNote, ...] | None = None  # None：这种格式不取图（如 xlsx、图片文件）


def _dump_block(block: Block) -> dict[str, Any]:
    item: dict[str, Any] = {"k": block.kind.value, "t": block.text}
    if block.level:
        item["l"] = block.level
    if block.page is not None:
        item["p"] = block.page
    return item


def dump_blocks(doc: ParsedDocument, report: Mapping[str, Any] | None = None) -> bytes:
    payload = {
        "version": BLOCKS_FORMAT_VERSION,
        "page_count": doc.page_count,
        "ocr_pages": list(doc.ocr_pages),
        "warnings": list(doc.warnings),
        "blocks": [_dump_block(block) for block in doc.blocks],
        "report": dict(report or {}),
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _load_block(item: Mapping[str, Any]) -> Block:
    page = item.get("p")
    return Block(
        kind=BlockKind(item["k"]),
        text=str(item["t"]),
        level=int(item.get("l", 0)),
        page=int(page) if page is not None else None,
    )


def load_blocks(raw: bytes) -> tuple[ParsedDocument, dict[str, Any]]:
    """读 blocks.json，返回 (文档, parse_report)。格式不对时抛 ValueError。"""
    try:
        payload = json.loads(raw)
        if payload.get("version") != BLOCKS_FORMAT_VERSION:
            raise ValueError(f"不支持的 blocks.json 版本: {payload.get('version')}")
        page_count = payload.get("page_count")
        doc = ParsedDocument(
            blocks=tuple(_load_block(item) for item in payload["blocks"]),
            page_count=int(page_count) if page_count is not None else None,
            ocr_pages=tuple(int(page) for page in payload.get("ocr_pages", ())),
            warnings=tuple(str(code) for code in payload.get("warnings", ())),
        )
        return doc, dict(payload.get("report") or {})
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError(f"blocks.json 格式不对: {exc}") from exc


def _render_block(block: Block) -> str:
    match block.kind:
        case BlockKind.HEADING:
            level = min(max(block.level, 1), MAX_HEADING_LEVEL)
            return "#" * level + " " + block.text
        case BlockKind.LIST_ITEM:
            return "- " + block.text
        case BlockKind.CODE:
            return "```\n" + block.text + "\n```"
        case BlockKind.FORMULA:
            return "$$\n" + block.text + "\n$$"
        case _:
            return block.text


def render_markdown(blocks: Sequence[Block]) -> str:
    """渲染 content.md 给人看；相邻列表项之间不空行。"""
    parts: list[str] = []
    previous: BlockKind | None = None
    for block in blocks:
        if parts:
            tight = previous is BlockKind.LIST_ITEM and block.kind is BlockKind.LIST_ITEM
            parts.append("\n" if tight else "\n\n")
        parts.append(_render_block(block))
        previous = block.kind
    return "".join(parts) + ("\n" if parts else "")
