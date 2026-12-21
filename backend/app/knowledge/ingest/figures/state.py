"""figures.json：每张图的识别结果（docs/design/knowledge-figures-v1.md 第 5.5 节）。

figure 阶段每处理完一批就整份写回；chunk 阶段读它把 FIGURE 块换成文字。键是图片原始字节的
sha256，和 FIGURE 块的 figure 一致：同一张图出现几处都只有一条。

- source 是写入时 blocks.json 的 sha256：对不上说明重新解析过，figure 阶段开始新的一轮，
  started_at 重新计时，沿用模型、提示词版本都相同的 described 结果；上一轮已收尾（finished）
  时也开始新的一轮，见 figures/plan.py；
- 读不懂的文件按空文件处理由调用方决定：load_figures 抛 ValueError。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

__all__ = [
    "FIGURES_FORMAT_VERSION",
    "DescriptionKind",
    "FigureItem",
    "FigureStatus",
    "FiguresFile",
    "SkipReason",
    "dump_figures",
    "load_figures",
]

FIGURES_FORMAT_VERSION = 1


class FigureStatus(StrEnum):
    PENDING = "pending"  # 还没描述；可重试的失败也留在这里，attempts 记已经试过几次
    DESCRIBED = "described"
    DECORATIVE = "decorative"  # 模型判为装饰图：不进正文
    FAILED = "failed"  # 重试用完或不可重试的错误；error 是错误码
    SKIPPED = "skipped"  # 没有调模型：reason 说明原因
    TIMEOUT = "timeout"  # 阶段总时长用完时还没轮到


class SkipReason(StrEnum):
    OVER_LIMIT = "over_limit"  # 超过知识库的 figure_max_per_document
    DISABLED = "disabled"  # 阶段开始时图片理解已经关了或不许外发
    REJECTED = "rejected"  # 网关拒绝（驻留越界、模型停用、没有可用候选），告警里带原因码


class DescriptionKind(StrEnum):
    TEXT = "text"
    DIAGRAM = "diagram"
    CHART = "chart"
    PHOTO = "photo"
    DECORATIVE = "decorative"
    UNKNOWN = "unknown"  # 模型输出不是约定的 JSON：整段当 content


@dataclass(frozen=True, slots=True)
class FigureItem:
    status: FigureStatus
    kind: DescriptionKind | None = None
    title: str = ""
    content: str = ""
    target: str | None = None  # 调用时用的模型 id 或路由别名
    model: str | None = None  # 实际命中的模型名（route_trace）
    prompt_version: int | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cost_cny: float = 0.0
    attempts: int = 0  # 已调用的次数（含失败）
    reason: SkipReason | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class FiguresFile:
    source: str  # 写入时 blocks.json 的 sha256
    started_at: float  # 这一轮开始的 Unix 时间（秒）
    items: Mapping[str, FigureItem] = field(default_factory=dict)
    # 这一轮已经收尾（文档进了分块）。重新解析出的 blocks.json 和上次一模一样时 source 相同，
    # 靠它区分「续接没做完的一轮」和「开始新的一轮」
    finished: bool = False


def _dump_item(item: FigureItem) -> dict[str, Any]:
    """只写非默认值，文件小一些。"""
    defaults = asdict(FigureItem(item.status))
    return {key: value for key, value in asdict(item).items() if value != defaults[key]} | {
        "status": item.status.value
    }


def dump_figures(figures: FiguresFile) -> bytes:
    payload = {
        "version": FIGURES_FORMAT_VERSION,
        "source": figures.source,
        "started_at": figures.started_at,
        "finished": figures.finished,
        "items": {digest: _dump_item(item) for digest, item in figures.items.items()},
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _load_item(raw: Mapping[str, Any]) -> FigureItem:
    kind = raw.get("kind")
    reason = raw.get("reason")
    prompt_version = raw.get("prompt_version")
    return FigureItem(
        status=FigureStatus(raw["status"]),
        kind=DescriptionKind(kind) if kind is not None else None,
        title=str(raw.get("title", "")),
        content=str(raw.get("content", "")),
        target=raw.get("target"),
        model=raw.get("model"),
        prompt_version=int(prompt_version) if prompt_version is not None else None,
        tokens_in=int(raw.get("tokens_in", 0)),
        tokens_out=int(raw.get("tokens_out", 0)),
        cost_cny=float(raw.get("cost_cny", 0.0)),
        attempts=int(raw.get("attempts", 0)),
        reason=SkipReason(reason) if reason is not None else None,
        error=raw.get("error"),
    )


def load_figures(raw: bytes) -> FiguresFile:
    """格式不对时抛 ValueError。"""
    try:
        payload = json.loads(raw)
        if payload.get("version") != FIGURES_FORMAT_VERSION:
            raise ValueError(f"不支持的 figures.json 版本: {payload.get('version')}")
        items = {str(key): _load_item(value) for key, value in payload["items"].items()}
        finished = bool(payload.get("finished", False))
        return FiguresFile(str(payload["source"]), float(payload["started_at"]), items, finished)
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError(f"figures.json 格式不对: {exc}") from exc
