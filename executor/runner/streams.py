"""stdout、stderr 的截留（5.4）：各留前 stream_bytes 个字节，超出的照读、丢弃、计数。

先脱敏，后截断（第 7 节）：比上限多留 slack 个字节（取最长的脱敏写法的字节数），在多留的这一段里
找完整的命中，再按原文截在上限处；跨过截断处的命中整段换成标记，不露出前半段。
"""

from __future__ import annotations

import codecs
from collections.abc import Callable

from runner.jsonsafe import clean_text
from runner.protocol import StreamCapture
from runner.redact import NO_REDACTION, Redactor


def _decode(data: bytes, *, final: bool) -> str:
    """按 UTF-8 解码，坏字节换成 U+FFFD；final 为假时末尾不完整的字符丢掉。"""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    return decoder.decode(data, final=final)


class StreamBuffer:
    """一路输出：留前 limit + slack 个字节，总字节数照计；预览截在 limit 处。"""

    def __init__(self, limit: int, slack: int = 0) -> None:
        self.limit = limit
        self.keep = limit + slack
        self.head = bytearray()
        self.total = 0

    def feed(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self.keep - len(self.head)
        if room > 0:
            self.head += chunk[:room]

    @property
    def truncated(self) -> bool:
        return self.total > self.limit

    def capture(self, redactor: Redactor = NO_REDACTION) -> StreamCapture:
        """先脱敏，再截到前 limit 个字节。截断处不完整的字符丢掉；NUL 换成 U+FFFD。"""
        text = _decode(bytes(self.head), final=self.total <= self.keep)
        end = len(text)
        if self.truncated:
            end = len(_decode(bytes(self.head[: self.limit]), final=False))
        kept = redactor.redact_prefix(text, end)
        return {"text": clean_text(kept), "truncated": self.truncated, "total_bytes": self.total}


class OutputBudget:
    """stdout、stderr 合计的上限：第一次超过时调 on_exceeded。"""

    def __init__(self, limit: int, on_exceeded: Callable[[], None]) -> None:
        self.limit = limit
        self.used = 0
        self.exceeded = False
        self._on_exceeded = on_exceeded

    def spend(self, size: int) -> None:
        self.used += size
        if self.used > self.limit and not self.exceeded:
            self.exceeded = True
            self._on_exceeded()
