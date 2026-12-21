"""送模型时附上的图片上下文：标题、图注、前后正文（knowledge-figures-v1.md 第 5.2 节）。"""

from __future__ import annotations

import pytest

from app.knowledge.ingest.figures.context import CONTEXT_CHARS, FigureContext, figure_contexts
from app.knowledge.ingest.parsing import Block, BlockKind

pytestmark = pytest.mark.unit

SHOT = "a" * 64
FLOW = "b" * 64


def heading(text: str, level: int = 1) -> Block:
    return Block(BlockKind.HEADING, text, level=level)


def paragraph(text: str) -> Block:
    return Block(BlockKind.PARAGRAPH, text)


def caption(text: str) -> Block:
    return Block(BlockKind.CAPTION, text)


def figure(digest: str) -> Block:
    return Block(BlockKind.FIGURE, "", figure=digest)


def test_context_takes_heading_caption_and_surrounding_body() -> None:
    blocks = [
        heading("安装"),
        paragraph("第一段"),
        heading("配置", level=2),
        Block(BlockKind.LIST_ITEM, "配置前先备份。"),
        figure(SHOT),
        caption("图 1 配置页"),
        Block(BlockKind.TABLE, "| 参数 | 值 |"),
        paragraph("保存后重启。"),
        figure(FLOW),
    ]

    contexts = figure_contexts(blocks)

    assert contexts[SHOT] == FigureContext(
        heading="配置",
        caption="图 1 配置页",
        before="第一段\n配置前先备份。",
        after="保存后重启。",
    )
    # 前一个块是正文不是图注；表格、图注、别的图都不算正文
    assert contexts[FLOW] == FigureContext(
        heading="配置", caption="", before="第一段\n配置前先备份。\n保存后重启。", after=""
    )


def test_caption_after_the_figure_wins_over_the_one_before() -> None:
    blocks = [caption("图 0 上一张"), figure(SHOT), caption("图 1 这一张")]
    assert figure_contexts(blocks)[SHOT].caption == "图 1 这一张"
    assert figure_contexts(blocks[:2])[SHOT].caption == "图 0 上一张"


def test_only_the_first_occurrence_counts() -> None:
    blocks = [heading("正文"), figure(SHOT), heading("附录"), paragraph("再放一次"), figure(SHOT)]
    [context] = figure_contexts(blocks).values()
    assert (context.heading, context.before, context.after) == ("正文", "", "再放一次")


def test_body_is_cut_to_the_nearest_context_chars() -> None:
    far, near = "远" * CONTEXT_CHARS, "近" * (CONTEXT_CHARS // 2)
    blocks = [paragraph(far), paragraph(near), figure(SHOT), paragraph("后" * 3 * CONTEXT_CHARS)]

    context = figure_contexts(blocks)[SHOT]

    assert len(context.before) == CONTEXT_CHARS
    assert context.before.startswith("远")
    assert context.before.endswith("\n" + near)  # 留离图最近的，按原文顺序拼
    assert context.after == "后" * CONTEXT_CHARS


def test_long_heading_and_caption_are_cut() -> None:
    blocks = [heading("题" * 300), figure(SHOT), caption("注" * 300)]
    context = figure_contexts(blocks)[SHOT]
    assert (len(context.heading), len(context.caption)) == (CONTEXT_CHARS, CONTEXT_CHARS)


def test_figure_blocks_without_digest_and_empty_context() -> None:
    blocks = [Block(BlockKind.FIGURE, ""), figure(SHOT)]
    contexts = figure_contexts(blocks)
    assert list(contexts) == [SHOT]
    assert contexts[SHOT].empty
    assert not FigureContext(after="x").empty
