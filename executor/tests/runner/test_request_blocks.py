"""带包的请求（store-v1.md 8.2）：第一行里的新字段，和后面紧跟的原始字节。

读管道要 Linux（Windows 的 select 只认 socket），所以分帧的规则在这里换掉最底层的那次读来测，
真的管道在 test_packaged_linux.py。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from typing import Any

import pytest

from runner import request as request_module
from runner.protocol import (
    PACKAGE_MAX_BYTES,
    SCRIPT_ARG_MAX_BYTES,
    SCRIPT_MAX_ARGS,
    SNAPSHOT_MAX_BYTES,
)
from runner.request import (
    PACKAGE_ENTRY_MAX_CHARS,
    READ_CHUNK,
    RequestError,
    RequestReader,
    parse_request,
)
from tests.runner.helpers import make_request

NO_BLOCKS = {"package": 0, "workspace": 0}
Feed = Callable[[Iterable[bytes]], RequestReader]


def _line(**fields: Any) -> bytes:
    return json.dumps({**make_request(""), **fields}).encode()


def _function(**fields: Any) -> bytes:
    base: dict[str, Any] = {
        "kind": "function",
        "entry": "app.main:run",
        "blocks": {"package": 10},
    }
    return _line(**{**base, **fields})


def _script(**fields: Any) -> bytes:
    base: dict[str, Any] = {
        "kind": "script",
        "entry": "",
        "script": "scripts/run.py",
        "blocks": {"package": 10, "workspace": 20},
    }
    return _line(**{**base, **fields})


# ---------------------------------------------------------------- 第一行


def test_requests_without_blocks_get_empty_values() -> None:
    line = json.dumps(make_request("def main():\n    return {}\n")).encode()
    request = parse_request(line)
    assert request["blocks"] == NO_BLOCKS
    assert (request["script"], request["args"]) == ("", [])


def test_function_package_request() -> None:
    request = parse_request(_function())
    assert (request["entry"], request["source"]) == ("app.main:run", "")
    assert request["blocks"] == {"package": 10, "workspace": 0}


def test_script_request() -> None:
    request = parse_request(_script(args=["--name", "报告 一", ""]))
    assert request["script"] == "scripts/run.py"
    assert request["args"] == ["--name", "报告 一", ""]
    assert (request["entry"], request["source"]) == ("", "")
    assert request["blocks"] == {"package": 10, "workspace": 20}


@pytest.mark.parametrize(
    "entry",
    ["main:run", "a.b_c.d1:_run", "x:" + "y" * (PACKAGE_ENTRY_MAX_CHARS - 2)],
)
def test_package_entries(entry: str) -> None:
    assert parse_request(_function(entry=entry))["entry"] == entry


@pytest.mark.parametrize(
    "entry",
    [
        "",
        None,
        "main",
        "main:",
        ":run",
        "a..b:run",
        ".a:run",
        "a:b:c",
        "a:b.c",
        "1a:run",
        "a-b:run",
        "a b:run",
        "模块:run",
        "a:run\n",
        "x:" + "y" * (PACKAGE_ENTRY_MAX_CHARS - 1),
    ],
)
def test_bad_package_entries(entry: str | None) -> None:
    with pytest.raises(RequestError):
        parse_request(_function(entry=entry))


@pytest.mark.parametrize(
    "fields",
    [
        {"source": "x = 1"},
        {"script": "scripts/run.py"},
        {"args": ["x"]},
        {"blocks": {"package": 10, "workspace": 1}},
        {"blocks": {"package": PACKAGE_MAX_BYTES + 1}},
        {"blocks": {"package": -1}},
        {"blocks": {"package": True}},
        {"blocks": {"package": "10"}},
        {"blocks": [10]},
        {"kind": "code"},
        {"kind": "analyze"},
    ],
)
def test_bad_function_package_fields(fields: dict[str, Any]) -> None:
    with pytest.raises(RequestError):
        parse_request(_function(**fields))


@pytest.mark.parametrize(
    "fields",
    [
        {"source": "x = 1"},
        {"entry": "main"},
        {"entry": "app:run"},
        {"blocks": {"package": 0}},
        {"blocks": {}},
        {"blocks": None},
        {"blocks": {"package": 10, "workspace": SNAPSHOT_MAX_BYTES + 1}},
        {"args": "x"},
        {"args": [1]},
        {"args": ["a\u0000b"]},
        {"args": ["\ud800"]},
        {"args": ["x" * (SCRIPT_ARG_MAX_BYTES + 1)]},
        {"args": [""] * (SCRIPT_MAX_ARGS + 1)},
    ],
)
def test_bad_script_fields(fields: dict[str, Any]) -> None:
    with pytest.raises(RequestError):
        parse_request(_script(**fields))


def test_script_argument_limits() -> None:
    args = ["测" * (SCRIPT_ARG_MAX_BYTES // 3)] * SCRIPT_MAX_ARGS
    assert parse_request(_script(args=args))["args"] == args


@pytest.mark.parametrize(
    "script",
    ["scripts/run.py", "scripts/tools/生成.py", "scripts/a b.py", "scripts/.hidden.py"],
)
def test_script_paths(script: str) -> None:
    assert parse_request(_script(script=script))["script"] == script


@pytest.mark.parametrize(
    "script",
    [
        "",
        None,
        1,
        "run.py",
        "/scripts/run.py",
        "scripts/run.sh",
        "scripts/.py",
        "scripts/",
        "scripts//run.py",
        "scripts/../run.py",
        "scripts/./run.py",
        "scripts\\run.py",
        "scripts/a\\b.py",
        "scripts/a\u0000.py",
        "scripts/cafe\u0301.py",
        "Scripts/run.py",
        "scripts/" + "a/" * 7 + "x.py",
        "scripts/" + "x" * 98 + ".py",
    ],
)
def test_bad_script_paths(script: object) -> None:
    with pytest.raises(RequestError):
        parse_request(_script(script=script))


def test_script_path_length_limit() -> None:
    long_path = "scripts/" + "/".join(["a" * 80] * 3) + ".py"
    assert len(long_path) == 253
    assert parse_request(_script(script=long_path))["script"] == long_path
    with pytest.raises(RequestError, match="255 个字符"):
        parse_request(_script(script="scripts/" + "/".join(["a" * 81] * 3) + ".py"))


# ---------------------------------------------------------------- 后面的块


@pytest.fixture
def feed(monkeypatch: pytest.MonkeyPatch) -> Feed:
    """每次读管道拿到 pieces 里的一段，读完是 EOF；要的比一段少时，余下的留给下一次。"""

    def _feed(pieces: Iterable[bytes]) -> RequestReader:
        queue = [piece for piece in pieces if piece]

        def _read(_fd: int, _deadline: float, size: int) -> bytes:
            if not queue:
                return b""
            piece = queue.pop(0)
            if len(piece) > size:
                queue.insert(0, piece[size:])
            return piece[:size]

        monkeypatch.setattr(request_module, "_read_chunk", _read)
        return RequestReader(0)

    return _feed


@pytest.mark.parametrize("step", [1, 2, 3, 7, 1000])
def test_blocks_survive_any_split(feed: Feed, step: int) -> None:
    """一行和两块不管怎么切开送到，读出来都一样；块里可以有换行。"""
    package, workspace = b"PK\n\n\x00" * 4, b"\n\x1f\x8b\n"
    wire = b'{"v": 1}\n' + package + workspace
    reader = feed(wire[start : start + step] for start in range(0, len(wire), step))
    assert reader.line(1) == b'{"v": 1}'
    assert reader.block(len(package)) == package
    assert reader.block(len(workspace)) == workspace


def test_large_block_is_read_in_pieces(feed: Feed) -> None:
    data = bytes(range(256)) * (3 * READ_CHUNK // 256)
    reader = feed([b"{}\n" + data[:100], data[100:]])
    assert reader.line(1) == b"{}"
    assert reader.block(len(data)) == data


def test_missing_and_short_blocks_are_rejected(feed: Feed) -> None:
    reader = feed([b"{}\n"])
    assert reader.line(1) == b"{}"
    with pytest.raises(RequestError, match="要 5 字节，只收到 0"):
        reader.block(5)
    reader = feed([b"{}\nabc"])
    reader.line(1)
    with pytest.raises(RequestError, match="要 5 字节，只收到 3"):
        reader.block(5)


def test_empty_block_reads_nothing(feed: Feed) -> None:
    reader = feed([b"{}\nabc"])
    reader.line(1)
    assert reader.block(0) == b""
    assert reader.block(3) == b"abc"


def test_line_limit_still_applies_with_blocks_behind(feed: Feed) -> None:
    reader = feed([b"x" * 20 + b"\n" + b"y" * 20])
    with pytest.raises(RequestError, match="超过 10 字节"):
        reader.line(1, max_bytes=10)
