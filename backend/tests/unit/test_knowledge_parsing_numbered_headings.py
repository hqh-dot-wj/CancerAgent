"""PDF 文本层的编号标题：认哪些行、不认哪些行、层级怎么排，以及 PDF 插件里的效果。"""

from __future__ import annotations

import pytest

from app.knowledge.ingest.parsing import BlockKind, ParseLimits
from app.knowledge.ingest.parsing.numbered_headings import (
    NumberKind,
    heading_levels,
    numbered_kind,
    split_numbered_headings,
)
from app.knowledge.ingest.parsing.plugins.pdf import PdfPlugin
from tests.corpus.knowledge.pdf import PdfPage, cjk_pdf

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("line", "kind"),
    [
        ("第一章 总则", NumberKind.CHAPTER),
        ("第三部分", NumberKind.CHAPTER),
        ("第二节 适用范围", NumberKind.SECTION),
        ("一、公司概况", NumberKind.HAN),
        ("十二、附则", NumberKind.HAN),
        ("（一）基本情况", NumberKind.HAN_PAREN),
        ("(二) 主要风险", NumberKind.HAN_PAREN),
        ("1.1 业务结构", NumberKind.DOTTED_2),
        ("2.1竞争格局", NumberKind.DOTTED_2),
        ("3.2.1 可比公司", NumberKind.DOTTED_3),
        ("1.2.3.4 Details", NumberKind.DOTTED_4),
    ],
)
def test_numbered_heading_lines(line: str, kind: NumberKind) -> None:
    assert numbered_kind(line) is kind


@pytest.mark.parametrize(
    "line",
    [
        "示例医疗成立于 2008 年，主营内窥镜",  # 正文
        "一、加强管理；二、提高效率。",  # 句内标点：一句话里的列举
        "一、主要风险如下：",  # 以冒号结尾的引导语
        "1. 拍照上传发票",  # 一级的阿拉伯数字编号：分不清是不是有序列表
        "2、选择费用类型",
        "2.5 亿元",  # 数字后面跟单位
        "1.5 倍",
        "1.1.2023 数据",  # 不是编号
        "一、公司概况……3",  # 目录行
        "1.1 业务结构 .......... 4",
        "1.1 业务结构 4",
        "1.1 营业收入 42.8 52.3",  # 表格行
        "一、" + "很长的标题" * 8,  # 超过长度上限
        "一、",  # 只有编号
        "1.1",
    ],
)
def test_lines_that_are_not_headings(line: str) -> None:
    assert numbered_kind(line) is None


def test_split_keeps_body_lines_together() -> None:
    lines = ["示例医疗（000000.SZ）：领跑者", "一、公司概况", "示例医疗成立于 2008 年，主营"]
    text = "\n".join([*lines, "内窥镜。", "1.1 业务结构"])
    assert split_numbered_headings(text) == [
        (None, "示例医疗（000000.SZ）：领跑者"),
        (NumberKind.HAN, "一、公司概况"),
        (None, "示例医疗成立于 2008 年，主营\n内窥镜。"),
        (NumberKind.DOTTED_2, "1.1 业务结构"),
    ]
    assert split_numbered_headings("没有标题的一段。\n第二行。") == [
        (None, "没有标题的一段。\n第二行。")
    ]


def test_levels_follow_the_kinds_used_in_the_document() -> None:
    assert heading_levels([NumberKind.HAN, NumberKind.DOTTED_2, NumberKind.HAN]) == {
        NumberKind.HAN: 1,
        NumberKind.DOTTED_2: 2,
    }
    # 有「第一章」时「一、」往下排一级；只有「1.1」的文档里它是 1 级
    assert heading_levels([NumberKind.HAN, NumberKind.CHAPTER])[NumberKind.HAN] == 2
    assert heading_levels([NumberKind.DOTTED_2]) == {NumberKind.DOTTED_2: 1}
    assert heading_levels(list(NumberKind))[NumberKind.DOTTED_4] == 6  # 最多 6 级
    # 幻灯片的页标题占了 1 级，编号标题从 2 级排起
    assert heading_levels([NumberKind.HAN, NumberKind.DOTTED_2], top=2) == {
        NumberKind.HAN: 2,
        NumberKind.DOTTED_2: 3,
    }


def test_pdf_plugin_splits_numbered_headings_out_of_the_text_layer() -> None:
    pages = [
        PdfPage(["示例医疗：领跑者", "一、公司概况", "示例医疗成立于 2008 年。", "1.1 业务结构"]),
        PdfPage(
            ["软镜业务收入 21.5 亿元，占比 50.2%。", "二、行业分析", "国内市场规模约 230 亿元。"]
        ),
    ]
    data = cjk_pdf(pages)
    doc = PdfPlugin().parse(data, filename="a.pdf", limits=ParseLimits())
    assert [(block.kind, block.text, block.level, block.page) for block in doc.blocks] == [
        (BlockKind.PARAGRAPH, "示例医疗：领跑者", 0, 1),
        (BlockKind.HEADING, "一、公司概况", 1, 1),
        (BlockKind.PARAGRAPH, "示例医疗成立于 2008 年。", 0, 1),
        (BlockKind.HEADING, "1.1 业务结构", 2, 1),
        (BlockKind.PARAGRAPH, "软镜业务收入 21.5 亿元，占比 50.2%。", 0, 2),
        (BlockKind.HEADING, "二、行业分析", 1, 2),
        (BlockKind.PARAGRAPH, "国内市场规模约 230 亿元。", 0, 2),
    ]
