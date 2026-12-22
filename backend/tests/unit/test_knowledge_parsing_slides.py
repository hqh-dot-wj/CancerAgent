"""幻灯片式 PDF 的页标题（parsing/slides.py，knowledge-figures-v1.md 第 8.4 节）。"""

from __future__ import annotations

import pytest

from app.knowledge.ingest.parsing.ir import BlockKind
from app.knowledge.ingest.parsing.limits import ParseLimits
from app.knowledge.ingest.parsing.numbered_headings import HEADING_MAX_CHARS
from app.knowledge.ingest.parsing.plugins.pdf import PdfPlugin
from app.knowledge.ingest.parsing.slides import (
    SLIDE_MAX_CHARS,
    PageText,
    is_slide_deck,
    repeated_lines,
    split_title,
)
from tests.corpus.knowledge import images
from tests.corpus.knowledge.pdf import A4_SIZE, SLIDE_SIZE, PdfImage, PdfPage, cjk_pdf

pytestmark = pytest.mark.unit

HEADER = "示例咨询 | 行业洞察"
TITLES = ("产品规划", "市场规模", "竞争格局", "团队介绍")
NONE: frozenset[str] = frozenset()


def _pages(texts: list[str], *, landscape: bool = True) -> list[PageText]:
    return [PageText(number, text, landscape) for number, text in enumerate(texts, start=1)]


def _parse(pages: list[PdfPage], size: tuple[int, int] = SLIDE_SIZE) -> list[tuple[object, ...]]:
    doc = PdfPlugin().parse(cjk_pdf(pages, size=size), filename="deck.pdf", limits=ParseLimits())
    return [(block.kind, block.text, block.level, block.page) for block in doc.blocks]


# ---------------------------------------------------------------- 是不是幻灯片


def test_slide_deck_is_landscape_pages_with_little_text() -> None:
    short = ["页标题\n一行正文。"] * 3
    assert is_slide_deck(_pages(short))
    # 个别页字多不要紧，看的是中位数
    assert is_slide_deck(_pages([*short, "字" * (SLIDE_MAX_CHARS + 1)]))


def test_portrait_single_page_and_dense_documents_are_not_slides() -> None:
    assert not is_slide_deck(_pages(["页标题\n一行正文。"] * 3, landscape=False))
    assert not is_slide_deck(_pages(["页标题\n一行正文。"]))
    assert not is_slide_deck(_pages(["字" * (SLIDE_MAX_CHARS + 1)] * 3))  # 横放的文字稿
    mixed = [*_pages(["a"] * 2), *_pages(["b"] * 2, landscape=False)]
    assert not is_slide_deck(mixed)  # 横版不到八成


# ---------------------------------------------------------------- 页标题


def test_title_is_the_first_line_and_keeps_the_rest_in_order() -> None:
    assert split_title("产品规划\n2026 年分三步走。\n\n第一步。", NONE) == (
        "",
        "产品规划",
        "2026 年分三步走。\n\n第一步。",
    )
    # 问号、感叹号结尾的页标题很常见
    assert split_title("下一个增长点在哪里？\n健康监测。", NONE) == (
        "",
        "下一个增长点在哪里？",
        "健康监测。",
    )


def test_title_skips_master_headers_and_numbers() -> None:
    texts = [f"{HEADER}\n0{number}\n{title}\n正文。" for number, title in enumerate(TITLES, 1)]
    repeated = repeated_lines(_pages(texts))
    # 页眉每页都有，「01」这类序号没有汉字和字母：都跳过，留在标题前面
    assert split_title(texts[0], repeated) == (f"{HEADER}\n01", "产品规划", "正文。")
    assert split_title(texts[0], NONE) == ("", HEADER, "01\n产品规划\n正文。")


def test_headers_need_four_pages_and_half_of_them() -> None:
    texts = [f"{HEADER}\n{title}\n正文。" for title in TITLES]
    assert repeated_lines(_pages(texts[:3])) == NONE
    # 只在一页上出现的页标题不算页眉；页码每页不同，数字统一了也算重复
    numbered = [f"第 {n} 页\n{title}\n正文。" for n, title in enumerate(TITLES, 1)]
    assert split_title(numbered[1], repeated_lines(_pages(numbered))) == (
        "第 2 页",
        "市场规模",
        "正文。",
    )


@pytest.mark.parametrize(
    "first",
    [
        "随着大模型和 AR 技术融合，各家厂商纷纷入局",  # 折行的半句话
        "核心观点：",  # 引出下文
        "页" * (HEADING_MAX_CHARS + 1),
    ],
)
def test_no_title_when_the_first_line_reads_like_a_sentence(first: str) -> None:
    assert split_title(f"{first}\n下一行。", NONE) is None


def test_title_is_looked_for_only_in_the_first_lines() -> None:
    assert split_title("2026/07/09\n01\n02\n页标题\n正文。", NONE) is None
    assert split_title("\n\n01\n\n", NONE) is None


# ---------------------------------------------------------------- PDF 插件


VALUE = "技术融合：增强现实与人工智能的结合"
DECK = [
    PdfPage(["AI 眼镜的潜在价值", VALUE, "眼镜集成了音频和摄像功能。"]),
    PdfPage(["市场规模", "一、国内市场", "2025 年国内出货量约 300 万台。"]),
    PdfPage(["随着大模型和 AR 技术融合，各家厂商纷纷入局，", "下半年起市场快速起量。"]),
]


def test_pdf_slides_get_one_title_per_page() -> None:
    assert _parse(DECK) == [
        (BlockKind.HEADING, "AI 眼镜的潜在价值", 1, 1),
        (BlockKind.PARAGRAPH, f"{VALUE}\n眼镜集成了音频和摄像功能。", 0, 1),
        (BlockKind.HEADING, "市场规模", 1, 2),
        (BlockKind.HEADING, "一、国内市场", 2, 2),  # 编号标题排在页标题下面
        (BlockKind.PARAGRAPH, "2025 年国内出货量约 300 万台。", 0, 2),
        # 第一行是半句话：这一页不认标题，接在上一页的标题下面
        (
            BlockKind.PARAGRAPH,
            "随着大模型和 AR 技术融合，各家厂商纷纷入局，\n下半年起市场快速起量。",
            0,
            3,
        ),
    ]


def test_pdf_portrait_pages_keep_numbered_headings_only() -> None:
    blocks = _parse(DECK, size=A4_SIZE)
    assert [block for block in blocks if block[0] is BlockKind.HEADING] == [
        (BlockKind.HEADING, "一、国内市场", 1, 2),
    ]


def test_pdf_slide_headers_stay_before_the_title_and_figures_after_the_page() -> None:
    chart = images.encoded(images.bar_chart([60, 90]), "JPEG")
    picture = PdfImage(chart, 480, 320, (240, 60, 480, 320))
    pages = [
        PdfPage([HEADER, title, "这一页的正文讲一件事。"], [picture] if number == 2 else [])
        for number, title in enumerate(TITLES, 1)
    ]
    data = cjk_pdf(pages, size=SLIDE_SIZE)
    doc = PdfPlugin().parse(data, filename="deck.pdf", limits=ParseLimits())
    headings = [(block.text, block.page) for block in doc.blocks if block.kind is BlockKind.HEADING]
    assert headings == [(title, number) for number, title in enumerate(TITLES, 1)]
    # 页眉留在原位（标题前面），清洗照常按每页的前两行把它当页眉删掉
    assert [(block.kind, block.text) for block in doc.blocks[:2]] == [
        (BlockKind.PARAGRAPH, HEADER),
        (BlockKind.HEADING, TITLES[0]),
    ]
    assert doc.figures is not None
    (figure,) = doc.figures
    assert figure.page == 2
    assert doc.blocks[figure.position - 1].page == 2  # 排在第 2 页最后一个块之后
    assert doc.blocks[figure.position].page == 3
