"""stdout、stderr 的截留（5.4）：各留前 stream_bytes 个字节，超出的照读、丢弃、计数。"""

from __future__ import annotations

from runner.jsonsafe import REPLACEMENT_CHAR
from runner.streams import OutputBudget, StreamBuffer


def test_keeps_everything_under_the_limit() -> None:
    buffer = StreamBuffer(16)
    buffer.feed(b"hello ")
    buffer.feed(b"world\n")
    assert buffer.capture() == {"text": "hello world\n", "truncated": False, "total_bytes": 12}


def test_keeps_the_head_and_counts_the_rest() -> None:
    buffer = StreamBuffer(4)
    for _ in range(3):
        buffer.feed(b"abcdef")
    assert buffer.capture() == {"text": "abcd", "truncated": True, "total_bytes": 18}


def test_drops_a_character_cut_in_half_by_the_limit() -> None:
    buffer = StreamBuffer(4)
    buffer.feed("ab汉字".encode())  # 汉 占 3 个字节，只留下了 2 个
    capture = buffer.capture()
    assert capture["text"] == "ab"
    assert capture["truncated"]


def test_replaces_bad_bytes_and_nul_when_not_truncated() -> None:
    buffer = StreamBuffer(16)
    buffer.feed(b"a\xffb\x00c\xe6")
    assert buffer.capture()["text"] == f"a{REPLACEMENT_CHAR}b{REPLACEMENT_CHAR}c{REPLACEMENT_CHAR}"


def test_exactly_at_the_limit_is_not_truncated() -> None:
    buffer = StreamBuffer(3)
    buffer.feed(b"abc")
    assert not buffer.capture()["truncated"]


def test_budget_fires_once_when_exceeded() -> None:
    calls: list[int] = []
    budget = OutputBudget(10, lambda: calls.append(1))
    budget.spend(10)
    assert calls == []
    budget.spend(1)
    budget.spend(5)
    assert calls == [1]
    assert budget.used == 16
