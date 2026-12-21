"""tsvector / tsquery 字面量：分词在应用里做完，PG 只按字面量解析，不再拆词。

SQL 里写 CAST(:tsv AS tsvector)、CAST(:q AS tsquery)，不经过 to_tsvector / to_tsquery。
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import chain

from app.knowledge.text.analyzer import ANALYZER, Analyzer
from app.knowledge.text.terms import EMPTY_TRIE, TermTrie

__all__ = [
    "MAX_EXPANDED_TERMS",
    "MAX_QUERY_TERMS",
    "build_tsquery",
    "build_tsvector",
    "expanded_query_lexemes",
    "query_lexemes",
    "quote_lexeme",
]

# PG 的上限：位置最大 16383，每个词最多 256 个位置，词长最多 2047 字节
MAX_POSITION = 16383
MAX_POSITIONS_PER_LEXEME = 256
MAX_LEXEME_BYTES = 2047
MAX_QUERY_TERMS = 32
MAX_EXPANDED_TERMS = 48
TITLE_WEIGHT = "A"

# 只在查询侧过滤的口语壳词（不影响索引词表与 ANALYZER_VERSION）：
# 仅当句中还存在其他实义词且该词不是用户显式登记的术语时才剔除，避免长问句 OR 召回全库噪音
_QUERY_FILLERS: frozenset[str] = frozenset(
    {"一下", "告诉", "帮我", "帮忙", "麻烦", "请问一下", "想知道", "请问下"}
)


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
    unique = list(dict.fromkeys(token for token in analyzer.tokens(query, terms) if _fits(token)))
    substantive = [token for token in unique if token not in _QUERY_FILLERS or token in terms.terms]
    chosen = substantive if substantive else unique
    return tuple(chosen)[:MAX_QUERY_TERMS]


def expanded_query_lexemes(
    query: str,
    terms: TermTrie = EMPTY_TRIE,
    *,
    analyzer: Analyzer = ANALYZER,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """返回 (基础查询词, 同义词额外展开词)，供检索拼 tsquery 与记入 RetrievalTrace。"""
    base = query_lexemes(query, terms, analyzer=analyzer)
    base_set = set(base)
    extra: dict[str, None] = {}
    for token in base:
        for syn in terms.expand(token):
            if syn not in base_set and _fits(syn):
                extra[syn] = None
            if len(base) + len(extra) >= MAX_EXPANDED_TERMS:
                break
    limit = max(0, MAX_EXPANDED_TERMS - len(base))
    return base, tuple(extra)[:limit]


def build_tsquery(
    query: str,
    terms: TermTrie = EMPTY_TRIE,
    *,
    analyzer: Analyzer = ANALYZER,
) -> str | None:
    """词与展开的同义词之间用 | 连接；没有词时返回 None，检索就跳过关键词路。"""
    base, extra = expanded_query_lexemes(query, terms, analyzer=analyzer)
    lexemes = (*base, *extra)
    if not lexemes:
        return None
    return " | ".join(quote_lexeme(token) for token in lexemes)
