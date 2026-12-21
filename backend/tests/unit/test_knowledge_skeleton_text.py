"""骨架：文本分析（规范化、术语树、分词、tsvector / tsquery 字面量、向量化输入）。"""

from __future__ import annotations

import uuid

import pytest

from app.knowledge.text import (
    ANALYZER,
    EMPTY_TRIE,
    TermTrie,
    TermTrieCache,
    build_tsquery,
    build_tsvector,
    embed_text,
    fold,
    normalize_term,
    query_lexemes,
)
from app.knowledge.text.lexemes import MAX_POSITION, MAX_POSITIONS_PER_LEXEME, MAX_QUERY_TERMS

pytestmark = pytest.mark.unit


def test_fold_normalizes_width_case_and_whitespace() -> None:
    assert fold("  ＡＰＩ　网关\t\n配置  ") == "api 网关 配置"


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("   ", "不能为空"),
        ("a" * 65, "64"),
        ("模型\u200b网关", "不可见"),
        ("+++", "字母、数字或汉字"),
    ],
)
def test_normalize_term_rejects_bad_terms(raw: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        normalize_term(raw)


def test_normalize_term_folds() -> None:
    assert normalize_term(" Visual  Studio  Code ") == "visual studio code"


def test_trie_longest_match_and_ascii_word_boundary() -> None:
    trie = TermTrie(["api", "api网关", "大模型"])
    assert trie.split("rapid api网关和大模型") == [
        ("rapid ", False),
        ("api网关", True),
        ("和", False),
        ("大模型", True),
    ]
    # 英文术语不能命中单词的一部分
    assert trie.split("apis") == [("apis", False)]


def test_trie_union_and_empty() -> None:
    merged = TermTrie.union([TermTrie(["甲"]), EMPTY_TRIE, TermTrie(["乙"])])
    assert merged.terms == frozenset({"甲", "乙"})
    assert TermTrie.union([EMPTY_TRIE]) is EMPTY_TRIE
    assert EMPTY_TRIE.split("") == []


def test_trie_cache_evicts_least_recent() -> None:
    cache = TermTrieCache(capacity=2)
    a, b, c = ((uuid.uuid4(), 1) for _ in range(3))
    cache.remember(a, TermTrie(["a"]))
    cache.remember(b, TermTrie(["b"]))
    assert cache.lookup(a) is not None  # a 变成最近使用
    cache.remember(c, TermTrie(["c"]))
    assert cache.lookup(b) is None
    assert cache.lookup(a) is not None
    assert cache.lookup(c) is not None


def test_tokens_keep_terms_and_drop_noise() -> None:
    trie = TermTrie([normalize_term("大模型网关"), normalize_term("的")])
    tokens = ANALYZER.tokens("请问大模型网关怎么配置？It's OK", trie)
    assert tokens[0] == "大模型网关"
    assert "网关" in tokens  # 术语在 jieba 下的子词也保留
    assert "配置" in tokens
    for noise in ("请问", "怎么", "s", "？", " "):
        assert noise not in tokens
    # 用户加的术语不按停用词过滤
    assert "的" in ANALYZER.tokens("我的书", trie)
    assert "的" not in ANALYZER.tokens("我的书")


def test_build_tsvector_weights_positions_and_escaping() -> None:
    assert build_tsvector(["安装指南"], "安装步骤") == "'安装':1A,3 '指南':2A '步骤':4"
    trie = TermTrie([normalize_term("o'reilly"), normalize_term("c:\\dir")])
    literal = build_tsvector([], "O'Reilly C:\\dir", trie)
    assert literal.startswith("'o''reilly':1")
    assert "'c:\\\\dir':" in literal
    assert build_tsvector([], "的 了") == ""


def test_build_tsvector_caps_positions() -> None:
    literal = build_tsvector([], " ".join(["安装"] * (MAX_POSITION + 10)))
    positions = literal.split(":", 1)[1].split(",")
    assert len(positions) == MAX_POSITIONS_PER_LEXEME
    assert positions[0] == "1"


def test_build_tsvector_clamps_late_positions() -> None:
    filler = " ".join(f"词{index}" for index in range(MAX_POSITION + 5))
    literal = build_tsvector([], filler + " 结尾 结尾")
    assert f"'结尾':{MAX_POSITION}" in literal
    assert f"'结尾':{MAX_POSITION},{MAX_POSITION}" not in literal


def test_build_tsquery_dedupes_and_limits() -> None:
    assert build_tsquery("安装 安装 步骤") == "'安装' | '步骤'"
    assert build_tsquery("的 了 吗") is None
    many = " ".join(f"词{index}" for index in range(MAX_QUERY_TERMS + 10))
    assert len(query_lexemes(many)) == MAX_QUERY_TERMS


def test_embed_text() -> None:
    assert embed_text(["产品", "安装"], "先装依赖") == "产品 > 安装\n先装依赖"
    assert embed_text([], "正文") == "正文"
    assert embed_text(["", ""], "正文") == "正文"
