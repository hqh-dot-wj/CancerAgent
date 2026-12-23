"""子进程里跑用户代码的部分（5.4、10.4）：ctx、错误分类、结果通道上的消息。

这里在测试进程里直接调 run_job，不设 rlimit、不装 seccomp；那些在 test_runner_linux.py。
"""

from __future__ import annotations

import errno
import json
from pathlib import Path
from typing import Any

import pytest

from runner.channel import ChildJob
from runner.jsonsafe import ELLIPSIS
from runner.protocol import (
    CODE_ERROR,
    ERROR_MESSAGE_MAX_CHARS,
    MEMORY_LIMIT,
    OUTPUT_INVALID,
    OUTPUT_TOO_LARGE,
    RESOURCE_LIMIT,
    RunnerKind,
)
from runner.redact import MARKER
from runner.usercode import Context, call_entry, classify, run_job, takes_ctx
from tests.redaction_support import FRAGMENT_MAX_CHARS, LONG_SECRET, SECRET, longest_fragment

pytestmark = pytest.mark.usefixtures("user_module")

OUTPUT_LIMIT = 4096


def _job(
    tmp_path: Path,
    source: str,
    kind: RunnerKind = "code",
    *,
    entry: str = "main",
    arguments: dict[str, object] | None = None,
    config: dict[str, object] | None = None,
    redact: list[str] | None = None,
) -> ChildJob:
    path = tmp_path / "main.py"
    path.write_text(source, encoding="utf-8", newline="\n")
    return {
        "kind": kind,
        "entry": entry,
        "source_path": str(path),
        "arguments": arguments or {},
        "config": config or {},
        "idempotency_key": "req-1",
        "timeout_ms": 1000,
        "memory_mb": 256,
        "output_bytes": OUTPUT_LIMIT,
        "fsize_bytes": 1024,
        "redact": redact or [],
    }


def _run(tmp_path: Path, source: str, kind: RunnerKind = "code", **job: Any) -> dict[str, Any]:
    """job 是 _job 的关键字参数。"""
    message = json.loads(run_job(_job(tmp_path, source, kind, **job)))
    assert isinstance(message, dict)
    return message


# ---------------------------------------------------------------- ctx


def test_context_reads_secrets_from_uppercase_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_KEY", "value-1234")
    ctx = Context({"unit": "c"}, "req-1")
    assert ctx.secret("api_key") == "value-1234"
    assert ctx.secret("API_KEY") == "value-1234"
    assert ctx.idempotency_key == "req-1"
    assert ctx.config["unit"] == "c"


@pytest.mark.parametrize(
    "name",
    ["missing_key", "path", "home", "pythonpath", "ld_preload", "ld_library_path", "bad-name"],
)
def test_context_secret_refuses_missing_and_reserved_names(name: str) -> None:
    with pytest.raises(KeyError):
        Context({}, "").secret(name)


def test_context_config_is_read_only() -> None:
    config: dict[str, object] = {"unit": "c"}
    ctx = Context(config, "")
    assert not hasattr(ctx.config, "__setitem__")
    config["unit"] = "f"
    assert ctx.config["unit"] == "c"
    assert not hasattr(ctx, "__dict__")


def test_context_repr_has_no_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_KEY", "value-1234")
    assert "value-1234" not in repr(Context({}, "req-1"))


def test_takes_ctx_only_for_keyword_only_parameter() -> None:
    def keyword(a: int, *, ctx: Context) -> None: ...
    def positional(ctx: Context) -> None: ...
    def plain(a: int) -> None: ...

    assert takes_ctx(keyword)
    assert not takes_ctx(positional)
    assert not takes_ctx(plain)
    assert not takes_ctx(print)


# ---------------------------------------------------------------- 调用


def test_function_kind_passes_ctx(tmp_path: Path) -> None:
    def entry(city: str, *, ctx: Context) -> dict[str, object]:
        return {"city": city, "unit": ctx.config["unit"], "key": ctx.idempotency_key}

    job = _job(tmp_path, "", "function", arguments={"city": "上海"}, config={"unit": "c"})
    assert call_entry(entry, job) == {"city": "上海", "unit": "c", "key": "req-1"}


def test_code_kind_never_passes_ctx(tmp_path: Path) -> None:
    def entry(*, ctx: Context) -> None: ...

    with pytest.raises(TypeError):
        call_entry(entry, _job(tmp_path, ""))


def test_ctx_cannot_be_passed_as_an_argument(tmp_path: Path) -> None:
    def entry(*, ctx: Context) -> None: ...

    with pytest.raises(TypeError, match="ctx"):
        call_entry(entry, _job(tmp_path, "", "function", arguments={"ctx": 1}))


# ---------------------------------------------------------------- 错误分类


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (MemoryError(), MEMORY_LIMIT),
        (OSError(errno.EFBIG, "File too large"), RESOURCE_LIMIT),
        (OSError(errno.ENOSPC, "No space left on device"), RESOURCE_LIMIT),
        (BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable"), RESOURCE_LIMIT),
        (OSError(errno.EMFILE, "Too many open files"), RESOURCE_LIMIT),
        (RuntimeError("can't start new thread"), RESOURCE_LIMIT),
        (PermissionError(errno.EPERM, "Operation not permitted"), CODE_ERROR),
        (FileNotFoundError(errno.ENOENT, "No such file"), CODE_ERROR),
        (RuntimeError("other"), CODE_ERROR),
        (ValueError("bad"), CODE_ERROR),
        (SystemExit(3), CODE_ERROR),
    ],
)
def test_classify(exc: BaseException, code: str) -> None:
    assert classify(exc) == code


# ---------------------------------------------------------------- run_job


def test_code_success(tmp_path: Path) -> None:
    source = "def main(a: int, b: int = 2) -> dict:\n    return {'sum': a + b, 'text': '你好'}\n"
    message = _run(tmp_path, source, arguments={"a": 1})
    assert message == {"status": "succeeded", "output": {"sum": 3, "text": "你好"}}


def test_async_entry(tmp_path: Path) -> None:
    source = (
        "import asyncio\n\n\nasync def main():\n    await asyncio.sleep(0)\n"
        "    return {'ok': True}\n"
    )
    assert _run(tmp_path, source)["output"] == {"ok": True}


def test_custom_entry_name(tmp_path: Path) -> None:
    message = _run(tmp_path, "def handler():\n    return {'x': 1}\n", entry="handler")
    assert message["output"] == {"x": 1}


def test_exception_becomes_code_error_with_user_traceback(tmp_path: Path) -> None:
    message = _run(tmp_path, "def main():\n    raise ValueError('坏了')\n")
    error = message["error"]
    assert message["status"] == "failed"
    assert error["code"] == CODE_ERROR
    assert error["type"] == "ValueError"
    assert error["message"] == "坏了"
    assert "main.py" in error["traceback"]
    assert "usercode.py" not in error["traceback"]


@pytest.mark.parametrize(
    ("source", "error_type"),
    [
        ("x = 1\n", "AttributeError"),
        ("main = 3\n", "TypeError"),
        ("def main(:\n", "SyntaxError"),
        ("import not_a_module_anywhere\n", "ModuleNotFoundError"),
        ("def main(a):\n    return {}\n", "TypeError"),
        ("import sys\n\n\ndef main():\n    sys.exit(3)\n", "SystemExit"),
        ("def main():\n    raise KeyboardInterrupt\n", "KeyboardInterrupt"),
    ],
)
def test_user_mistakes_are_code_errors(tmp_path: Path, source: str, error_type: str) -> None:
    error = _run(tmp_path, source)["error"]
    assert error["code"] == CODE_ERROR
    assert error["type"] == error_type


def test_memory_error_is_memory_limit(tmp_path: Path) -> None:
    error = _run(tmp_path, "def main():\n    raise MemoryError\n")["error"]
    assert error["code"] == MEMORY_LIMIT
    assert error["type"] == "MemoryError"


@pytest.mark.parametrize(
    ("returned", "code"),
    [
        ("[1, 2]", OUTPUT_INVALID),
        ("None", OUTPUT_INVALID),
        ("{'x': float('nan')}", OUTPUT_INVALID),
        ("{'x': 2 ** 53}", OUTPUT_INVALID),
        ("{'x': 'a\\x00b'}", OUTPUT_INVALID),
        ("{'x': object()}", OUTPUT_INVALID),
        (f"{{'x': 'a' * {OUTPUT_LIMIT}}}", OUTPUT_TOO_LARGE),
    ],
)
def test_return_value_checks(tmp_path: Path, returned: str, code: str) -> None:
    error = _run(tmp_path, f"def main():\n    return {returned}\n")["error"]
    assert error["code"] == code


def test_unprintable_exception_message(tmp_path: Path) -> None:
    source = (
        "class Odd(Exception):\n    def __str__(self):\n        raise RuntimeError('no')\n\n\n"
        "def main():\n    raise Odd()\n"
    )
    error = _run(tmp_path, source)["error"]
    assert error["type"] == "Odd"
    assert "Odd" in error["message"]


def test_analyze_kind_does_not_call_the_entry(tmp_path: Path) -> None:
    source = "def main(city: str):\n    raise AssertionError('不该被调用')\n"
    message = _run(tmp_path, source, "analyze")
    assert message["status"] == "succeeded"
    assert message["analysis"]["found"]
    assert message["analysis"]["parameters"][0]["schema"] == {"type": "string"}


def test_analyze_kind_reports_missing_entry(tmp_path: Path) -> None:
    message = _run(tmp_path, "x = 1\n", "analyze")
    assert message["analysis"]["found"] is False


# ---------------------------------------------------------------- 脱敏（第 7 节）


def test_secret_in_exception_is_redacted_in_message_and_traceback(tmp_path: Path) -> None:
    source = f"def main():\n    raise ValueError('key={SECRET}')\n"
    error = _run(tmp_path, source, redact=[SECRET])["error"]
    assert error["message"] == f"key={MARKER}"
    assert SECRET not in error["traceback"]
    assert MARKER in error["traceback"]


@pytest.mark.parametrize("before", [1, len(LONG_SECRET) // 2, len(LONG_SECRET) - 1])
def test_message_cut_never_shows_the_head_of_a_secret(tmp_path: Path, before: int) -> None:
    """消息截到 2000 个字符：跨过截断处的密钥整段换成标记，前半段不露出来。"""
    padding = ERROR_MESSAGE_MAX_CHARS - len(ELLIPSIS) - before
    source = f"def main():\n    raise ValueError('x' * {padding} + '{LONG_SECRET}' + 'y' * 100)\n"
    error = _run(tmp_path, source, redact=[LONG_SECRET])["error"]
    assert len(error["message"]) <= ERROR_MESSAGE_MAX_CHARS
    assert longest_fragment(error["message"], LONG_SECRET) <= FRAGMENT_MAX_CHARS
    assert longest_fragment(error["traceback"], LONG_SECRET) <= FRAGMENT_MAX_CHARS


def test_without_a_list_nothing_is_redacted(tmp_path: Path) -> None:
    source = f"def main():\n    raise ValueError('{SECRET}')\n"
    assert _run(tmp_path, source)["error"]["message"] == SECRET
