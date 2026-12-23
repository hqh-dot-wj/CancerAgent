"""stdout、stderr 的截留（5.4）：各留前 stream_bytes 个字节，超出的照读、丢弃、计数。"""

from __future__ import annotations

import pytest

from runner.jsonsafe import REPLACEMENT_CHAR
from runner.protocol import STREAM_PREVIEW_BYTES
from runner.redact import MARKER, Redactor
from runner.streams import OutputBudget, StreamBuffer
from tests.redaction_support import FRAGMENT_MAX_CHARS, LONG_SECRET, SECRET, longest_fragment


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


def test_redacts_secrets_in_the_preview() -> None:
    redactor = Redactor([SECRET])
    buffer = StreamBuffer(64, redactor.max_bytes)
    buffer.feed(f"token={SECRET}\n".encode())
    assert buffer.capture(redactor)["text"] == f"token={MARKER}\n"


def test_slack_keeps_bytes_past_the_limit_but_preview_stops_at_it() -> None:
    buffer = StreamBuffer(4, 3)
    buffer.feed(b"abcdefghij")
    assert bytes(buffer.head) == b"abcdefg"
    assert buffer.capture() == {"text": "abcd", "truncated": True, "total_bytes": 10}


@pytest.mark.parametrize("before", [1, len(LONG_SECRET) // 2, len(LONG_SECRET) - 1])
def test_secret_across_the_64_kib_cut_is_not_half_shown(before: int) -> None:
    """密钥恰好跨过 64 KiB 的截断处：预览里不出现它超过 8 个字符的片段。"""
    redactor = Redactor([LONG_SECRET])
    buffer = StreamBuffer(STREAM_PREVIEW_BYTES, redactor.max_bytes)
    head = b"x" * (STREAM_PREVIEW_BYTES - before)
    buffer.feed(head + LONG_SECRET.encode() + b"y" * 1000)
    capture = buffer.capture(redactor)
    assert capture["truncated"] is True
    assert capture["total_bytes"] == len(head) + len(LONG_SECRET) + 1000
    assert capture["text"] == head.decode() + MARKER
    assert longest_fragment(capture["text"], LONG_SECRET) <= FRAGMENT_MAX_CHARS


def test_secret_fed_in_small_chunks_across_the_cut() -> None:
    redactor = Redactor([LONG_SECRET])
    buffer = StreamBuffer(STREAM_PREVIEW_BYTES, redactor.max_bytes)
    data = b"x" * (STREAM_PREVIEW_BYTES - 10) + LONG_SECRET.encode() * 3
    for start in range(0, len(data), 7):
        buffer.feed(data[start : start + 7])
    text = buffer.capture(redactor)["text"]
    assert longest_fragment(text, LONG_SECRET) <= FRAGMENT_MAX_CHARS


def test_secret_after_a_multibyte_cut_is_handled() -> None:
    """截断处切开了一个汉字，后面紧跟着密钥：汉字丢掉，密钥不露。"""
    redactor = Redactor([LONG_SECRET])
    buffer = StreamBuffer(8, redactor.max_bytes)
    buffer.feed("abcdefg汉".encode() + LONG_SECRET.encode())
    assert buffer.capture(redactor)["text"] == "abcdefg"


def test_untruncated_text_is_redacted_in_full() -> None:
    redactor = Redactor([SECRET])
    buffer = StreamBuffer(1024, redactor.max_bytes)
    buffer.feed(f"{SECRET} ".encode() * 3)
    capture = buffer.capture(redactor)
    assert capture == {"text": f"{MARKER} " * 3, "truncated": False, "total_bytes": 63}
