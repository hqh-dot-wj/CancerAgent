"""入库分段与分块：句子切分、装箱与重叠、末块下限、表格重复表头、标题路径栈。"""

from __future__ import annotations

import pytest

from app.knowledge.ingest.chunking import (
    ParagraphDraft,
    ParagraphKind,
    build_chunks,
    build_paragraphs,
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
    blocks = [
        Block(BlockKind.HEADING, "安装", level=1, page=1),
        Block(BlockKind.PARAGRAPH, "先装依赖。", page=1),
        Block(BlockKind.LIST_ITEM, "再配置环境。", page=2),
        Block(BlockKind.HEADING, "配置", level=2, page=2),
        Block(BlockKind.PARAGRAPH, "填写密钥。", page=2),
        Block(BlockKind.HEADING, "附录", level=1),
        Block(BlockKind.HEADING, "空章节", level=2),
        Block(BlockKind.HEADING, "FAQ", level=1),
        Block(BlockKind.PARAGRAPH, "常见问题。"),
        Block(BlockKind.TABLE, table, page=3),
        Block(BlockKind.CODE, "print(1)\n"),
    ]
    assert build_paragraphs(blocks, policy()) == [
        ParagraphDraft(("安装",), "先装依赖。\n再配置环境。", 1, 2),
        ParagraphDraft(("安装", "配置"), "填写密钥。", 2, 2),
        ParagraphDraft(("附录",), "空章节"),
        ParagraphDraft(("FAQ",), "常见问题。"),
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
    assert [p.title_path for p in paragraphs] == [(), ("乙",)]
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
