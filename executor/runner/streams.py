"""stdout、stderr 的截留（5.4）：各留前 stream_bytes 个字节，超出的照读、丢弃、计数。"""

from __future__ import annotations

import codecs
from collections.abc import Callable

from runner.jsonsafe import clean_text
from runner.protocol import StreamCapture


class StreamBuffer:
    """一路输出：留前 limit 个字节，总字节数照计。"""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.head = bytearray()
        self.total = 0

    def feed(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self.limit - len(self.head)
        if room > 0:
            self.head += chunk[:room]

    @property
    def truncated(self) -> bool:
        return self.total > self.limit

    def capture(self) -> StreamCapture:
        """按 UTF-8 解码，坏字节换成 U+FFFD；截断处不完整的字符丢掉；NUL 也换成 U+FFFD。"""
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        text = decoder.decode(bytes(self.head), final=not self.truncated)
        return {"text": clean_text(text), "truncated": self.truncated, "total_bytes": self.total}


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
