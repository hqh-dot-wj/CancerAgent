"""入库分段与分块：句子切分、装箱与重叠、末块下限、表格重复表头、标题路径栈、短段合并。"""

from __future__ import annotations

import pytest

from app.knowledge.ingest.chunking import (
    ParagraphDraft,
    ParagraphKind,
    build_chunks,
    build_paragraphs,
    compact_titles,
    merge_short_paragraphs,
    pack,
    split_sentences,
    split_table,
)
from app.knowledge.ingest.parsing import Block, BlockKind
from app.knowledge.schemas.common import ChunkPolicy

pytestmark = pytest.mark.unit


def policy(**fields: int) -> ChunkPolicy:
    return ChunkPolicy.model_validate(fields)


def test_split_sentences_keeps_text_and_protects_decimals() -> None:
    text = "第一句。第二句！Third one. 3.14 is pi, see example.com"
    sentences = split_sentences(text)
    assert sentences == ["第一句。", "第二句！", "Third one. ", "3.14 is pi, see example.com"]
    assert "".join(sentences) == text


def test_split_sentences_after_nfkc_and_line_breaks() -> None:
    assert split_sentences("你好!世界?好的") == ["你好!", "世界?", "好的"]
    assert split_sentences("一\n二") == ["一\n", "二"]
    assert split_sentences("他说：“好了。”然后走了") == ["他说：“好了。”", "然后走了"]


def test_pack_respects_max_and_overlap() -> None:
    pieces = ["aaaa", "bbbb", "cccc"]
    assert pack(pieces, max_chars=8) == ["aaaabbbb", "cccc"]
    assert pack(pieces, max_chars=8, overlap=1) == ["aaaabbbb", "bbbbcccc"]


def test_pack_overlap_never_repeats_a_whole_chunk() -> None:
    chunks = pack(["a" * 6, "b" * 6, "c" * 6], max_chars=10, overlap=2)
    assert chunks == ["a" * 6, "b" * 6, "c" * 6]


def test_pack_hard_cuts_long_piece() -> None:
    assert pack(["x" * 25], max_chars=10) == ["x" * 10, "x" * 10, "x" * 5]


def test_pack_moves_sentences_to_short_tail() -> None:
    pieces = ["a" * 50, "b" * 45, "c" * 10]
    assert pack(pieces, max_chars=100) == ["a" * 50 + "b" * 45, "c" * 10]
    assert pack(pieces, max_chars=100, min_chars=30) == ["a" * 50, "b" * 45 + "c" * 10]


def test_pack_keeps_short_tail_when_it_cannot_grow() -> None:
    pieces = ["a" * 95, "c" * 10]
    assert pack(pieces, max_chars=100, min_chars=30) == ["a" * 95, "c" * 10]


TABLE_HEADER = "| 名称 | 说明 |\n| --- | --- |"
TABLE_ROWS = [f"| 项目{i:02d} | 第{i:02d}项的描述内容 |" for i in range(30)]
TABLE = TABLE_HEADER + "\n" + "\n".join(TABLE_ROWS)


def test_split_table_repeats_header() -> None:
    pieces = split_table(TABLE, 200)
    assert len(pieces) > 1
    rows: list[str] = []
    for piece in pieces:
        assert len(piece) <= 200
        assert piece.startswith(TABLE_HEADER + "\n")
        rows += piece.split("\n")[2:]
    assert rows == TABLE_ROWS


def test_split_table_short_is_unchanged() -> None:
    assert split_table("| a |\n| --- |\n| 1 |", 200) == ["| a |\n| --- |\n| 1 |"]


def test_paragraphs_follow_heading_stack() -> None:
    table = "| a |\n| --- |\n| 1 |"
    install = "先安装运行所需的全部依赖包。"
    configure = "在配置文件里填写访问密钥、服务地址和端口。"
    faq = "这里汇总了安装和使用过程中的常见问题与解答。"
    blocks = [
        Block(BlockKind.HEADING, "安装", level=1, page=1),
        Block(BlockKind.PARAGRAPH, install, page=1),
        Block(BlockKind.LIST_ITEM, "再配置好环境变量和网络代理。", page=2),
        Block(BlockKind.HEADING, "配置", level=2, page=2),
        Block(BlockKind.PARAGRAPH, configure, page=2),
        Block(BlockKind.HEADING, "附录", level=1),
        Block(BlockKind.HEADING, "空章节", level=2),
        Block(BlockKind.HEADING, "FAQ", level=1),
        Block(BlockKind.PARAGRAPH, faq),
        Block(BlockKind.TABLE, table, page=3),
        Block(BlockKind.CODE, "print(1)\n"),
    ]
    # 正文都不短于分块下限，不触发短段合并；「空章节」在别的小节，也不合并。
    # 没有正文的标题自己成段，路径含它自己
    assert build_paragraphs(blocks, policy(chunk_min_chars=20)) == [
        ParagraphDraft(("安装",), f"{install}\n再配置好环境变量和网络代理。", 1, 2),
        ParagraphDraft(("安装", "配置"), configure, 2, 2),
        ParagraphDraft(("附录", "空章节"), "空章节"),
        ParagraphDraft(("FAQ",), faq),
        ParagraphDraft(("FAQ",), table, 3, 3, ParagraphKind.TABLE),
        ParagraphDraft(("FAQ",), "print(1)", kind=ParagraphKind.CODE),
    ]


def test_heading_level_zero_counts_as_level_one() -> None:
    blocks = [
        Block(BlockKind.HEADING, "甲", level=0),
        Block(BlockKind.HEADING, "乙", level=1),
        Block(BlockKind.PARAGRAPH, "正文"),
    ]
    paragraphs = build_paragraphs(blocks, policy())
    # 「甲」与「乙」同级：「甲」没有正文，自己成一段（路径是它自己），和「乙」不是同一节，不合并。
    # 要是 0 级被当成「乙」的上级，「乙」那段的路径会是 ("甲", "乙")
    assert [p.title_path for p in paragraphs] == [("甲",), ("乙",)]
    assert [p.content for p in paragraphs] == ["甲", "正文"]


def test_long_body_splits_at_sentence_ends() -> None:
    sentence = "这是一个用于测试分段的句子。"
    text = sentence * 40
    paragraphs = build_paragraphs(
        [Block(BlockKind.PARAGRAPH, text)], policy(paragraph_max_chars=200, chunk_max_chars=150)
    )
    assert len(paragraphs) > 1
    assert all(len(p.content) <= 200 for p in paragraphs)
    assert all(p.content.endswith("。") for p in paragraphs)
    assert "".join(p.content for p in paragraphs) == text


def test_body_blocks_start_new_paragraph_when_full() -> None:
    blocks = [Block(BlockKind.PARAGRAPH, "甲" * 120), Block(BlockKind.PARAGRAPH, "乙" * 120)]
    paragraphs = build_paragraphs(blocks, policy(paragraph_max_chars=200, chunk_max_chars=150))
    assert [p.content for p in paragraphs] == ["甲" * 120, "乙" * 120]


def test_long_table_paragraphs_repeat_header() -> None:
    paragraphs = build_paragraphs(
        [Block(BlockKind.TABLE, TABLE)], policy(paragraph_max_chars=200, chunk_max_chars=150)
    )
    assert len(paragraphs) > 1
    assert all(p.kind is ParagraphKind.TABLE for p in paragraphs)
    assert all(p.content.startswith(TABLE_HEADER) for p in paragraphs)


def test_chunks_overlap_one_sentence() -> None:
    sentences = [f"第{i:02d}句话的内容稍微长一点。" for i in range(20)]
    draft = ParagraphDraft(("手册",), "".join(sentences))
    rules = policy(chunk_min_chars=20, chunk_max_chars=100, overlap_sentences=1)
    chunks = build_chunks(draft, rules)
    assert len(chunks) > 1
    assert all(len(chunk) <= 100 for chunk in chunks)
    for previous, following in zip(chunks, chunks[1:], strict=False):
        assert split_sentences(following)[0] == split_sentences(previous)[-1]
    assert split_sentences(chunks[0])[0] == sentences[0]
    assert chunks[-1].endswith(sentences[-1])


def test_short_paragraph_is_one_chunk() -> None:
    draft = ParagraphDraft((), "很短的一段。")
    assert build_chunks(draft, policy()) == ["很短的一段。"]


def test_table_chunks_repeat_header() -> None:
    draft = ParagraphDraft((), TABLE, kind=ParagraphKind.TABLE)
    chunks = build_chunks(draft, policy(chunk_min_chars=20, chunk_max_chars=150))
    assert len(chunks) > 1
    assert all(chunk.startswith(TABLE_HEADER) and len(chunk) <= 150 for chunk in chunks)


def test_code_chunks_split_by_lines() -> None:
    code = "\n".join(f"line_{i:03d} = {i}" for i in range(40))
    draft = ParagraphDraft((), code, kind=ParagraphKind.CODE)
    chunks = build_chunks(
        draft, policy(chunk_min_chars=20, chunk_max_chars=100, overlap_sentences=0)
    )
    assert all(len(chunk) <= 100 for chunk in chunks)
    assert "\n".join(chunks).split("\n") == code.split("\n")


def test_single_long_sentence_is_hard_cut() -> None:
    draft = ParagraphDraft((), "字" * 250)
    chunks = build_chunks(draft, policy(chunk_min_chars=20, chunk_max_chars=100))
    assert chunks == ["字" * 100, "字" * 100, "字" * 50]


def test_ordinal_headings_are_ignored_but_years_kept() -> None:
    body = "这一节的正文足够长，不会被当成短段合并到别处去。"
    blocks = [
        Block(BlockKind.HEADING, "01", level=1),
        Block(BlockKind.HEADING, "市场数据", level=1),
        Block(BlockKind.PARAGRAPH, body),
        Block(BlockKind.HEADING, "（2）", level=2),
        Block(BlockKind.HEADING, "3.", level=2),
        Block(BlockKind.HEADING, "2023", level=2),
        Block(BlockKind.PARAGRAPH, body),
    ]
    paragraphs = build_paragraphs(blocks, policy(chunk_min_chars=20))
    assert [p.title_path for p in paragraphs] == [("市场数据",), ("市场数据", "2023")]
    assert all("01" not in p.content for p in paragraphs)


def test_compact_titles_keeps_longer_and_first_of_duplicates() -> None:
    # 下层是「前缀 + 上层」：留下层
    sub = "以旧换新：各地集中采购持续推进"
    assert compact_titles(["总结", "各地集中采购持续推进", sub]) == ("总结", sub)
    # 上层包含下层：留上层；比较时忽略全半角、大小写和空白
    assert compact_titles(["内窥镜：6月软镜5亿", "6月 软镜 5亿"]) == ("内窥镜：6月软镜5亿",)
    assert compact_titles(["Part A", "part a"]) == ("Part A",)
    # 子节名虽然是上层标题里的一段，但不到它的一半长：是子节，保留
    endoscope = "内窥镜：6月软镜5亿元，硬镜5.5亿元"
    assert compact_titles([endoscope, "6月软镜5亿元，硬镜5.5亿元", "软镜"]) == (endoscope, "软镜")
    # 完全相同、隔着别的层级：只留第一次
    assert compact_titles(["6月同比+8%", "设备数据", "6月同比+8%", "医学影像"]) == (
        "6月同比+8%",
        "设备数据",
        "医学影像",
    )
    assert compact_titles([]) == ()


def test_duplicated_heading_levels_collapse_in_paragraphs() -> None:
    blocks = [
        Block(BlockKind.HEADING, "集中采购持续推进", level=2),
        Block(BlockKind.HEADING, "以旧换新政策：集中采购持续推进", level=3),
        Block(BlockKind.PARAGRAPH, "医保局连续出台一系列医疗服务价格项目立项指南。"),
    ]
    paragraphs = build_paragraphs(blocks, policy(chunk_min_chars=20))
    assert [p.title_path for p in paragraphs] == [("以旧换新政策：集中采购持续推进",)]


def draft(path: tuple[str, ...], content: str, page: int | None = None) -> ParagraphDraft:
    return ParagraphDraft(path, content, page, page)


LONG = "长" * 30


def test_short_paragraph_merges_forward_into_its_subsection() -> None:
    merged = merge_short_paragraphs(
        [draft(("专题",), "专题系列七", 1), draft(("专题", "6月数据"), LONG, 2)],
        min_chars=20,
        max_chars=100,
    )
    assert merged == [ParagraphDraft(("专题", "6月数据"), f"专题系列七\n{LONG}", 1, 2)]


def test_empty_path_short_paragraph_only_merges_with_empty_paths() -> None:
    # 空路径是任何路径的前缀：按前缀判断，第一个标题前的短段（或标题没认出来的图表结论句）
    # 会被并进不相干的章节
    preamble, section = draft((), "专题系列七", 1), draft(("6月数据",), LONG, 2)
    assert merge_short_paragraphs([preamble, section], min_chars=20, max_chars=100) == [
        preamble,
        section,
    ]
    assert merge_short_paragraphs([section, preamble], min_chars=20, max_chars=100) == [
        section,
        preamble,
    ]
    # 都没有标题时照常合并
    plain = [draft((), "短句", 1), draft((), LONG, 2)]
    merged = merge_short_paragraphs(plain, min_chars=20, max_chars=100)
    assert merged == [ParagraphDraft((), f"短句\n{LONG}", 1, 2)]


def test_short_paragraph_merges_backward_when_next_is_another_section() -> None:
    funding = ("资金来源",)
    merged = merge_short_paragraphs(
        [
            draft((*funding, "1）中央财政"), LONG, 5),
            draft(funding, "3）院端自筹资金", 5),
            draft(("采购数据",), LONG, 6),
        ],
        min_chars=20,
        max_chars=100,
    )
    assert merged == [
        ParagraphDraft((*funding, "1）中央财政"), f"{LONG}\n3）院端自筹资金", 5, 5),
        draft(("采购数据",), LONG, 6),
    ]


def test_short_paragraphs_in_sibling_sections_stay_apart() -> None:
    # 幻灯片里只有图表标题的页：各在自己的小节，关键数字在标题里
    pages = [
        draft(("超声：6月14亿",), "超声季度招投标数据", 10),
        draft(("生命信息：6月12亿",), "生命信息季度招投标数据", 11),
        draft(("内窥镜", "软镜"), "软镜需求旺盛", 12),
        draft(("内窥镜", "硬镜"), "硬镜稳步开展", 12),
    ]
    assert merge_short_paragraphs(pages, min_chars=20, max_chars=100) == pages


def test_short_paragraphs_cascade_and_respect_limits() -> None:
    table = ParagraphDraft(("甲",), "| a |\n| --- |\n| 1 |", kind=ParagraphKind.TABLE)
    merged = merge_short_paragraphs(
        [draft(("甲",), "一"), draft(("甲",), "二"), draft(("甲", "乙"), "三"), table],
        min_chars=20,
        max_chars=100,
    )
    # 三个短段逐个往后并，最后一段并不进表格，也没有前一段可并，原样留下
    assert merged == [ParagraphDraft(("甲", "乙"), "一\n二\n三"), table]
    # 合并后会超过段落上限时不并
    over = merge_short_paragraphs(
        [draft(("甲",), "短"), draft(("甲",), LONG)], min_chars=20, max_chars=len(LONG) + 1
    )
    assert over == [draft(("甲",), "短"), draft(("甲",), LONG)]


# ---------------------------------------------------------------- 标题、OCR 页、表格的邻段


def test_heading_only_slide_keeps_its_own_title_path() -> None:
    """只有标题的幻灯片：标题段的路径是它自己，不会因为路径为空并进上一页。"""
    blocks = [
        Block(BlockKind.HEADING, "团队介绍", level=1, page=4),
        Block(BlockKind.PARAGRAPH, "研发中心 120 人。", page=4),
        Block(BlockKind.HEADING, "谢谢", level=1, page=5),
    ]
    assert build_paragraphs(blocks, policy()) == [
        ParagraphDraft(("团队介绍",), "研发中心 120 人。", 4, 4),
        ParagraphDraft(("谢谢",), "谢谢", 5, 5),
    ]


BODY = "这一页的正文足够长，不会被当成短段合并到别处去。"


def test_ocr_page_headings_do_not_carry_over_to_local_pages() -> None:
    blocks = [
        Block(BlockKind.HEADING, "一、概况", level=1, page=1),
        Block(BlockKind.PARAGRAPH, BODY, page=1),
        Block(BlockKind.HEADING, "二、估值", level=1, page=2),  # 第 2 页是 OCR 页
        Block(BlockKind.HEADING, "2.1 可比公司", level=2, page=2),
        Block(BlockKind.PARAGRAPH, BODY, page=2),
        Block(BlockKind.PARAGRAPH, BODY, page=3),  # 本地页，认不出「风险提示」这类标题
    ]
    paragraphs = build_paragraphs(blocks, policy(chunk_min_chars=20), ocr_pages=(2,))
    assert [(p.title_path, p.page_start) for p in paragraphs] == [
        (("一、概况",), 1),
        (("二、估值", "2.1 可比公司"), 2),
        ((), 3),
    ]
    # 没有 OCR 页时，标题照旧一直管到下一个标题
    plain = build_paragraphs(blocks, policy(chunk_min_chars=20))
    assert [p.title_path for p in plain][-1] == ("二、估值", "2.1 可比公司")


def test_local_headings_survive_an_ocr_page_without_headings() -> None:
    blocks = [
        Block(BlockKind.HEADING, "一、概况", level=1, page=1),
        Block(BlockKind.PARAGRAPH, BODY, page=1),
        Block(BlockKind.PARAGRAPH, BODY, page=2),  # OCR 页上没有标题
        Block(BlockKind.PARAGRAPH, BODY, page=3),
        Block(BlockKind.HEADING, "附表", level=1, page=4),  # OCR 页上只有标题：自己成段
    ]
    paragraphs = build_paragraphs(blocks, policy(chunk_min_chars=20), ocr_pages=(2, 4))
    assert [(p.title_path, p.content.count(BODY)) for p in paragraphs] == [
        (("一、概况",), 3),
        (("附表",), 0),
    ]


SMALL_TABLE = "| 指标 | 2025A |\n| --- | --- |\n| 营收 | 42.8 |"


def test_caption_right_before_a_table_goes_with_the_table() -> None:
    long_text = "预计公司未来三年营业收入保持较快增长，其中软镜业务增速快于整体。"
    blocks = [
        Block(BlockKind.HEADING, "盈利预测", level=1, page=4),
        Block(BlockKind.PARAGRAPH, long_text, page=4),
        Block(BlockKind.CAPTION, "表 1:盈利预测", page=4),
        Block(BlockKind.TABLE, SMALL_TABLE, page=4),
        Block(BlockKind.CAPTION, "图 2:可比公司估值", page=4),  # 后面不是表格：照旧当正文
        Block(BlockKind.PARAGRAPH, long_text, page=4),
    ]
    paragraphs = build_paragraphs(blocks, policy(chunk_min_chars=20))
    assert [(p.kind, p.content) for p in paragraphs] == [
        (ParagraphKind.TEXT, long_text),
        (ParagraphKind.TABLE, f"表 1:盈利预测\n{SMALL_TABLE}"),
        (ParagraphKind.TEXT, f"图 2:可比公司估值\n{long_text}"),
    ]


def test_short_lead_in_and_note_join_the_table() -> None:
    path = ("审批",)
    table = ParagraphDraft(path, SMALL_TABLE, 2, 2, ParagraphKind.TABLE)
    merged = merge_short_paragraphs(
        [
            draft(path, LONG, 1),
            draft(path, "各级审批人见下表。", 2),
            table,
            draft(path, "注：金额单位为元。", 2),
            draft(("打款",), LONG, 3),
        ],
        min_chars=20,
        max_chars=200,
    )
    assert merged == [
        draft(path, LONG, 1),
        ParagraphDraft(
            path,
            f"各级审批人见下表。\n{SMALL_TABLE}\n注：金额单位为元。",
            2,
            2,
            ParagraphKind.TABLE,
        ),
        draft(("打款",), LONG, 3),
    ]


def test_note_after_a_table_prefers_the_table_over_the_next_paragraph() -> None:
    path = ("审批",)
    table = ParagraphDraft(path, SMALL_TABLE, kind=ParagraphKind.TABLE)
    merged = merge_short_paragraphs(
        [table, draft(path, "数据来源：公司公告"), draft(path, LONG)], min_chars=20, max_chars=200
    )
    assert [p.content for p in merged] == [f"{SMALL_TABLE}\n数据来源：公司公告", LONG]
    # 别的小节里的表格不收
    other = ParagraphDraft(("附表",), SMALL_TABLE, kind=ParagraphKind.TABLE)
    apart = merge_short_paragraphs(
        [other, draft(path, "注：单位为元。")], min_chars=20, max_chars=200
    )
    assert apart == [other, draft(path, "注：单位为元。")]


def test_split_table_repeats_lead_lines_with_the_header() -> None:
    text = f"表 3：项目清单\n{TABLE}\n注：按项目编号排序。"
    pieces = split_table(text, 200)
    assert len(pieces) > 1
    assert all(piece.startswith(f"表 3：项目清单\n{TABLE_HEADER}\n") for piece in pieces)
    assert all(len(piece) <= 200 for piece in pieces)
    assert pieces[-1].endswith("注：按项目编号排序。")
    rows = [line for piece in pieces for line in piece.split("\n")[3:]]
    assert rows == [*TABLE_ROWS, "注：按项目编号排序。"]
