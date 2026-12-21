"""tsvector / tsquery 字面量：分词在应用里做完，PG 只按字面量解析，不再拆词。

SQL 里写 CAST(:tsv AS tsvector)、CAST(:q AS tsquery)，不经过 to_tsvector / to_tsquery。
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import chain

from app.knowledge.text.analyzer import ANALYZER, Analyzer
from app.knowledge.text.terms import EMPTY_TRIE, TermTrie

__all__ = [
    "MAX_QUERY_TERMS",
    "build_tsquery",
    "build_tsvector",
    "query_lexemes",
    "quote_lexeme",
]

# PG 的上限：位置最大 16383，每个词最多 256 个位置，词长最多 2047 字节
MAX_POSITION = 16383
MAX_POSITIONS_PER_LEXEME = 256
MAX_LEXEME_BYTES = 2047
MAX_QUERY_TERMS = 32
TITLE_WEIGHT = "A"


def quote_lexeme(token: str) -> str:
    """单引号包起来；词里的 \\ 写成 \\\\，' 写成 ''。"""
    return "'" + token.replace("\\", "\\\\").replace("'", "''") + "'"


def _fits(token: str) -> bool:
    return len(token.encode("utf-8")) <= MAX_LEXEME_BYTES


def build_tsvector(
    title_path: Sequence[str],
    content: str,
    terms: TermTrie = EMPTY_TRIE,
    *,
    analyzer: Analyzer = ANALYZER,
) -> str:
    """标题词在前、权重 A；正文词在后、不标权重（即 D）。位置从 1 起顺序编号。

    同一个词的位置合并写成 '安装':1A,5，不依赖 PG 合并重复词。
    """
    title_tokens = [token for title in title_path for token in analyzer.tokens(title, terms)]
    weighted = chain(
        ((token, TITLE_WEIGHT) for token in title_tokens),
        ((token, "") for token in analyzer.tokens(content, terms)),
    )
    positions: dict[str, list[tuple[int, str]]] = {}
    for index, (token, weight) in enumerate(weighted, start=1):
        slots = positions.setdefault(token, [])
        position = min(index, MAX_POSITION)
        full = len(slots) >= MAX_POSITIONS_PER_LEXEME
        if not full and not (slots and slots[-1][0] == position) and _fits(token):
            slots.append((position, weight))
    return " ".join(
        f"{quote_lexeme(token)}:{','.join(f'{pos}{weight}' for pos, weight in slots)}"
        for token, slots in positions.items()
        if slots
    )


def query_lexemes(
    query: str,
    terms: TermTrie = EMPTY_TRIE,
    *,
    analyzer: Analyzer = ANALYZER,
) -> tuple[str, ...]:
    """查询分词去重后的前 MAX_QUERY_TERMS 个词，执行详情里的 query_terms 就是它。"""
    unique = dict.fromkeys(token for token in analyzer.tokens(query, terms) if _fits(token))
    return tuple(unique)[:MAX_QUERY_TERMS]


def build_tsquery(
    query: str,
    terms: TermTrie = EMPTY_TRIE,
    *,
    analyzer: Analyzer = ANALYZER,
) -> str | None:
    """词之间用 | 连接；没有词时返回 None，检索就跳过关键词路。"""
    lexemes = query_lexemes(query, terms, analyzer=analyzer)
    if not lexemes:
        return None
    return " | ".join(quote_lexeme(token) for token in lexemes)
