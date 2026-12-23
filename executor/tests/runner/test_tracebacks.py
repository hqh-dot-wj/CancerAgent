"""只留用户代码帧的 traceback（5.4）：去掉运行器和导入机制的帧，最多 TRACEBACK_MAX_BYTES。"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from runner import usercode
from runner.protocol import TRACEBACK_MAX_BYTES
from runner.redact import MARKER, Redactor
from runner.tracebacks import LINE_MAX_CHARS, OMITTED, RUNNER_DIR, clip_traceback
from runner.tracebacks import format_user_traceback as format_tb
from tests.redaction_support import FRAGMENT_MAX_CHARS, LONG_SECRET, longest_fragment

pytestmark = pytest.mark.usefixtures("user_module")

FAILING = """\
def helper(value):
    return 1 / value


def main():
    return helper(0)
"""
CHAINED = """\
def main():
    try:
        {}["missing"]
    except KeyError as exc:
        raise ValueError("bad config") from exc
"""


def _raise_from(tmp_path: Path, source: str) -> tuple[BaseException, str]:
    path = tmp_path / "main.py"
    path.write_text(source, encoding="utf-8", newline="\n")
    try:
        usercode.invoke(
            {
                "kind": "code",
                "entry": "main",
                "source_path": str(path),
                "arguments": {},
                "config": {},
                "idempotency_key": "",
                "timeout_ms": 1000,
                "memory_mb": 256,
                "output_bytes": 1024,
                "fsize_bytes": 1024,
                "redact": [],
            }
        )
    except Exception as exc:
        return exc, str(path)
    raise AssertionError("用户代码应该抛异常")


def _files(text: str) -> set[str]:
    return set(re.findall(r'File "([^"]+)"', text))


def test_keeps_only_frames_from_user_code(tmp_path: Path) -> None:
    exc, path = _raise_from(tmp_path, FAILING)
    text = format_tb(exc, path)
    assert text.startswith("Traceback (most recent call last):\n")
    assert f'File "{path}", line 6, in main' in text
    assert f'File "{path}", line 2, in helper' in text
    assert text.rstrip().endswith("ZeroDivisionError: division by zero")
    assert _files(text) == {path}


def test_filters_every_exception_in_the_chain(tmp_path: Path) -> None:
    exc, path = _raise_from(tmp_path, CHAINED)
    text = format_tb(exc, path)
    assert "KeyError: 'missing'" in text
    assert "ValueError: bad config" in text
    assert "direct cause" in text
    assert _files(text) == {path}


def test_syntax_errors_point_at_the_user_line(tmp_path: Path) -> None:
    exc, path = _raise_from(tmp_path, "def main(:\n    pass\n")
    assert isinstance(exc, SyntaxError)
    text = format_tb(exc, path)
    assert f'File "{path}", line 1' in text
    assert "SyntaxError" in text
    assert _files(text) == {path}


def test_runner_frames_are_recognised_by_directory() -> None:
    assert os.path.isdir(RUNNER_DIR)
    assert os.path.normcase(os.path.dirname(usercode.__file__)) == RUNNER_DIR


def test_clip_keeps_the_innermost_lines() -> None:
    lines = [f"line {index}" for index in range(5000)]
    text = clip_traceback("\n".join(lines))
    assert len(text.encode()) <= TRACEBACK_MAX_BYTES
    assert text.startswith(OMITTED)
    assert text.endswith("line 4999\n")


def test_clip_shortens_long_lines() -> None:
    text = clip_traceback("x" * (LINE_MAX_CHARS * 3))
    assert len(text) == LINE_MAX_CHARS + 1
    assert text.endswith("…\n")


def test_clip_keeps_short_tracebacks_as_they_are() -> None:
    assert clip_traceback("a\nb\n") == "a\nb\n"


@pytest.mark.parametrize("before", [1, len(LONG_SECRET) // 2, len(LONG_SECRET) - 1])
def test_line_cut_never_shows_the_head_of_a_secret(tmp_path: Path, before: int) -> None:
    """每行截到 LINE_MAX_CHARS：先脱敏后截断，跨过截断处的密钥不露出前半段。"""
    prefix = len("ValueError: ")
    padding = LINE_MAX_CHARS - 1 - prefix - before
    source = f"def main():\n    raise ValueError('x' * {padding} + '{LONG_SECRET}' + 'y' * 100)\n"
    exc, path = _raise_from(tmp_path, source)
    text = format_tb(exc, path, Redactor([LONG_SECRET]))
    assert longest_fragment(text, LONG_SECRET) <= FRAGMENT_MAX_CHARS
    assert MARKER in text


def test_traceback_is_redacted_before_lines_are_dropped(tmp_path: Path) -> None:
    source = f"def main():\n    raise ValueError('{LONG_SECRET}\\n' * 2000)\n"
    exc, path = _raise_from(tmp_path, source)
    text = format_tb(exc, path, Redactor([LONG_SECRET]))
    assert len(text.encode()) <= TRACEBACK_MAX_BYTES
    assert longest_fragment(text, LONG_SECRET) <= FRAGMENT_MAX_CHARS
