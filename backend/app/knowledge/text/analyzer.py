"""分词：fold → 术语最长匹配 → 其余片段交给 jieba 搜索模式 → 过滤。

jieba 全进程只有一个 Tokenizer，第一次用时加锁初始化（加载词典约 1 秒）。
分词规则一改，ANALYZER_VERSION 就加 1，后台按版本重算词位。
"""

from __future__ import annotations

import logging
import threading
from typing import Any

import jieba

from app.knowledge.text.normalize import fold, is_word
from app.knowledge.text.stopwords import STOPWORDS
from app.knowledge.text.terms import EMPTY_TRIE, TermTrie

__all__ = ["ANALYZER", "ANALYZER_VERSION", "MAX_TOKEN_CHARS", "Analyzer"]

ANALYZER_VERSION = 1
MAX_TOKEN_CHARS = 64


def _keep(token: str) -> bool:
    """单个英文字母（it's 拆出的 s）没有区分度，和停用词一起丢掉。"""
    if len(token) > MAX_TOKEN_CHARS or not is_word(token) or token in STOPWORDS:
        return False
    return not (len(token) == 1 and token.isascii() and token.isalpha())


class Analyzer:
    def __init__(self) -> None:
        self._tokenizer: Any = None
        self._lock = threading.Lock()

    def _jieba(self) -> Any:
        if self._tokenizer is None:
            with self._lock:
                if self._tokenizer is None:
                    jieba.setLogLevel(logging.WARNING)
                    tokenizer = jieba.Tokenizer()
                    tokenizer.initialize()
                    self._tokenizer = tokenizer
        return self._tokenizer

    def warm_up(self) -> None:
        """提前加载 jieba 词典（约 1 秒、阻塞）。

        应用启动时放到线程里调，第一个检索请求就不会卡住事件循环。
        """
        self._jieba()

    def _cut(self, text: str) -> list[str]:
        pieces: list[str] = [piece.strip() for piece in self._jieba().lcut_for_search(text)]
        return pieces

    def tokens(self, text: str, terms: TermTrie = EMPTY_TRIE) -> list[str]:
        """命中的术语整段算一个词，并补上它在 jieba 下的子词：问到术语的一部分也能匹配上。

        术语是用户明确加的，不按停用词过滤；其余的词按 _keep 过滤。
        """
        out: list[str] = []
        for segment, is_term in terms.split(fold(text)):
            pieces = self._cut(segment)
            if is_term:
                out.append(segment)
                pieces = [piece for piece in pieces if piece != segment]
            out.extend(piece for piece in pieces if _keep(piece))
        return out


ANALYZER = Analyzer()
