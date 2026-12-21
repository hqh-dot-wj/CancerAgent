"""文本分析：规范化、分词、术语前缀树、tsvector / tsquery 字面量、向量化输入。

索引、查询、术语共用这里的规则；规则一改就加 ANALYZER_VERSION。
"""

from app.knowledge.text.analyzer import ANALYZER, ANALYZER_VERSION, Analyzer
from app.knowledge.text.embed_text import embed_text, paragraph_sha
from app.knowledge.text.lexemes import (
    build_tsquery,
    build_tsvector,
    expanded_query_lexemes,
    query_lexemes,
)
from app.knowledge.text.normalize import fold
from app.knowledge.text.terms import (
    EMPTY_TRIE,
    TermTrie,
    TermTrieCache,
    normalize_term,
    term_trie_for,
)

__all__ = [
    "ANALYZER",
    "ANALYZER_VERSION",
    "EMPTY_TRIE",
    "Analyzer",
    "TermTrie",
    "TermTrieCache",
    "build_tsquery",
    "build_tsvector",
    "embed_text",
    "expanded_query_lexemes",
    "paragraph_sha",
    "fold",
    "normalize_term",
    "query_lexemes",
    "term_trie_for",
]
