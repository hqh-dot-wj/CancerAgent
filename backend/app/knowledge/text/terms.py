"""术语前缀树：分词前先按术语最长匹配，命中的整段当一个词，jieba 不会把它拆开。

每个知识库一棵树，按 (kb_id, term_version) 在进程内做 LRU 缓存：术语一改版本号就变，
旧键自然被挤出，不需要主动失效。jieba 词典是全进程共享的，所以库的术语不往 jieba 里加。
"""

from __future__ import annotations

import threading
import unicodedata
import uuid
from collections import OrderedDict, defaultdict
from collections.abc import Iterable, Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge.tables import KnowledgeBaseTable, TermTable
from app.knowledge.text.normalize import fold, is_word

__all__ = [
    "EMPTY_TRIE",
    "MAX_SYNONYMS_PER_TERM",
    "MAX_TERM_CHARS",
    "TermTrie",
    "TermTrieCache",
    "normalize_term",
    "term_trie_for",
]

MAX_TERM_CHARS = 64
MAX_SYNONYMS_PER_TERM = 16
TRIE_CACHE_SIZE = 256
_MIN_GROUP_SIZE = 2

type _Node = dict[str, _Node]
_END = ""  # 子节点的键都是单个字符，空串不会和它们冲突


def normalize_term(raw: str) -> str:
    """规范化并校验术语。不合法时抛 ValueError，消息给人看，接口转成 TERM_INVALID。"""
    term = fold(raw)
    if not term:
        raise ValueError("术语不能为空")
    if len(term) > MAX_TERM_CHARS:
        raise ValueError(f"术语不能超过 {MAX_TERM_CHARS} 个字符")
    if any(unicodedata.category(ch).startswith("C") for ch in term):
        raise ValueError("术语不能含控制字符或不可见字符")
    if not is_word(term):
        raise ValueError("术语至少要含一个字母、数字或汉字")
    return term


def _ascii_alnum(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


def _inside_ascii_word(text: str, boundary: int) -> bool:
    """boundary 两侧都是 ASCII 字母数字：英文术语在这里切开会命中半个单词（api 命中 rapid）。"""
    return (
        0 < boundary < len(text)
        and _ascii_alnum(text[boundary - 1])
        and _ascii_alnum(text[boundary])
    )


def _build_equivalents(groups: Iterable[Sequence[str]]) -> dict[str, tuple[str, ...]]:
    """把多组同义词按连通分量合并为等价类（A=B 且 B=C 时，A/B/C 互为同义词）。"""
    adj: dict[str, set[str]] = defaultdict(set)
    for raw_group in groups:
        cleaned = [item for item in dict.fromkeys(raw_group) if item]
        if len(cleaned) < _MIN_GROUP_SIZE:
            continue
        first = cleaned[0]
        for other in cleaned[1:]:
            adj[first].add(other)
            adj[other].add(first)
    visited: set[str] = set()
    equivalents: dict[str, tuple[str, ...]] = {}
    for seed in sorted(adj):
        if seed in visited:
            continue
        stack = [seed]
        component: set[str] = set()
        while stack:
            curr = stack.pop()
            if curr in component:
                continue
            component.add(curr)
            stack.extend(adj[curr] - component)
        visited |= component
        ordered = tuple(sorted(component))
        for member in ordered:
            equivalents[member] = ordered
    return equivalents


class TermTrie:
    """不可变的术语前缀树与同义词等价表。术语和同义词均应已经过 normalize_term。"""

    __slots__ = ("_equivalents", "_root", "terms")

    def __init__(
        self,
        terms: Iterable[str] = (),
        *,
        synonym_groups: Iterable[Sequence[str]] = (),
    ) -> None:
        groups = [tuple(group) for group in synonym_groups]
        all_words = set(term for term in terms if term)
        for group in groups:
            all_words.update(word for word in group if word)
        self.terms: frozenset[str] = frozenset(all_words)
        self._equivalents: dict[str, tuple[str, ...]] = _build_equivalents(groups)
        self._root: _Node = {}
        for term in self.terms:
            self._insert(term)

    def _insert(self, term: str) -> None:
        node = self._root
        for ch in term:
            node = node.setdefault(ch, {})
        node[_END] = {}

    def __len__(self) -> int:
        return len(self.terms)

    def expand(self, token: str) -> tuple[str, ...]:
        """返回 token 及其同义词（token 本身排第一，其余按字典序）；无同义词时只返回 (token,)。"""
        group = self._equivalents.get(token)
        if group is None:
            return (token,)
        return (token, *(item for item in group if item != token))

    @classmethod
    def union(cls, tries: Sequence[TermTrie]) -> TermTrie:
        """查询时用参与检索的所有库的术语与同义词并集。"""
        non_empty = [trie for trie in tries if trie.terms]
        if not non_empty:
            return EMPTY_TRIE
        if len(non_empty) == 1:
            return non_empty[0]
        merged_terms = frozenset().union(*(trie.terms for trie in non_empty))
        groups = [group for trie in non_empty for group in set(trie._equivalents.values())]
        return cls(merged_terms, synonym_groups=groups)

    def longest_match(self, text: str, start: int) -> int:
        """从 start 起能匹配的最长术语的结束位置；匹配不到时返回 start。"""
        if _inside_ascii_word(text, start):
            return start
        node, best, index = self._root, start, start
        while index < len(text):
            child = node.get(text[index])
            if child is None:
                break
            node, index = child, index + 1
            if _END in node and not _inside_ascii_word(text, index):
                best = index
        return best

    def split(self, text: str) -> list[tuple[str, bool]]:
        """把文本切成 (片段, 是否术语)；没有术语时整段原样返回。"""
        if not self.terms:
            return [(text, False)] if text else []
        segments: list[tuple[str, bool]] = []
        plain_start = index = 0
        while index < len(text):
            end = self.longest_match(text, index)
            if end == index:
                index += 1
                continue
            if plain_start < index:
                segments.append((text[plain_start:index], False))
            segments.append((text[index:end], True))
            plain_start = index = end
        if plain_start < len(text):
            segments.append((text[plain_start:], False))
        return segments


EMPTY_TRIE = TermTrie()


class TermTrieCache:
    """进程内 LRU：键是 (kb_id, term_version)。"""

    def __init__(self, capacity: int = TRIE_CACHE_SIZE) -> None:
        self._capacity = capacity
        self._items: OrderedDict[tuple[uuid.UUID, int], TermTrie] = OrderedDict()
        self._lock = threading.Lock()

    def lookup(self, key: tuple[uuid.UUID, int]) -> TermTrie | None:
        with self._lock:
            trie = self._items.get(key)
            if trie is not None:
                self._items.move_to_end(key)
            return trie

    def remember(self, key: tuple[uuid.UUID, int], trie: TermTrie) -> None:
        with self._lock:
            self._items[key] = trie
            self._items.move_to_end(key)
            while len(self._items) > self._capacity:
                self._items.popitem(last=False)


_DEFAULT_CACHE = TermTrieCache()


async def _load_tries(
    session: AsyncSession, kb_ids: Sequence[uuid.UUID]
) -> dict[tuple[uuid.UUID, int], TermTrie]:
    """版本号、术语和同义词在同一条语句里读：缓存键和内容出自同一个快照。"""
    stmt = (
        select(
            KnowledgeBaseTable.id,
            KnowledgeBaseTable.term_version,
            TermTable.term,
            TermTable.synonyms,
        )
        .select_from(KnowledgeBaseTable)
        .outerjoin(TermTable, TermTable.kb_id == KnowledgeBaseTable.id)
        .where(KnowledgeBaseTable.id.in_(kb_ids))
    )
    rows = (await session.execute(stmt)).all()
    grouped_terms: dict[tuple[uuid.UUID, int], list[str]] = defaultdict(list)
    grouped_syns: dict[tuple[uuid.UUID, int], list[tuple[str, ...]]] = defaultdict(list)
    for kb_id, version, term, synonyms in rows:
        key = (kb_id, version)
        bucket = grouped_terms[key]
        if term is not None:
            bucket.append(term)
            if synonyms:
                grouped_syns[key].append((term, *synonyms))
    return {
        key: TermTrie(terms, synonym_groups=grouped_syns.get(key, ()))
        for key, terms in grouped_terms.items()
    }


async def term_trie_for(
    session: AsyncSession,
    kb_versions: Mapping[uuid.UUID, int],
    *,
    cache: TermTrieCache | None = None,
) -> TermTrie:
    """这些库术语的并集前缀树。kb_versions 是调用方已经读到的 term_version。

    缓存没命中时按库里当前的版本加载；它可能比调用方读到的新，用新的只会多认几个术语。
    """
    active = cache if cache is not None else _DEFAULT_CACHE
    tries: list[TermTrie] = []
    missing: list[uuid.UUID] = []
    for kb_id, version in kb_versions.items():
        hit = active.lookup((kb_id, version))
        if hit is None:
            missing.append(kb_id)
        else:
            tries.append(hit)
    if missing:
        loaded = await _load_tries(session, missing)
        for key, trie in loaded.items():
            active.remember(key, trie)
        tries.extend(loaded.values())
    return TermTrie.union(tries)
