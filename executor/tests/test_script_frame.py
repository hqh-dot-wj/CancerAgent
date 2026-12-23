"""脚本的结果帧（store-v1.md 8.2）：一行 JSON 加一块快照，长度不符、形状不对都是坏帧。"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from app.frame import FRAME_MAX_BYTES, parse_frame
from app.sandbox.fake import failure_frame, script_reply
from app.script_frame import (
    CHANGES_MAX,
    SCRIPT_FRAME_MAX_BYTES,
    parse_script_frame,
)
from runner.protocol import (
    PACKAGE_INVALID,
    SNAPSHOT_MAX_BYTES,
    WORKSPACE_MAX_BYTES,
    WORKSPACE_TOO_LARGE,
    ChangeInfo,
)

ADDED: ChangeInfo = {"path": "a.txt", "size": 1, "kind": "added"}
SNAPSHOT = b"\x1f\x8b\nsnapshot\n\nbytes"


def _reply(snapshot: bytes = b"", **fields: Any) -> bytes:
    """一份合规的脚本结果帧，fields 盖掉同名字段。"""
    line, _, _ = script_reply(snapshot=snapshot).partition(b"\n")
    return json.dumps({**json.loads(line), **fields}).encode() + b"\n" + snapshot


def _failed(code: str, **fields: Any) -> bytes:
    error = {"code": code, "type": "", "message": "", "traceback": ""}
    base = {"status": "failed", "error": error, "exit_code": None}
    return _reply(**{**base, **fields})


def _bad(raw: bytes) -> bool:
    return parse_script_frame(raw) == (None, b"")


def test_frame_with_a_snapshot() -> None:
    raw = script_reply(exit_code=3, stdout="hi", changes=[ADDED], snapshot=SNAPSHOT)
    frame, snapshot = parse_script_frame(raw)
    assert frame is not None
    assert (frame.get("exit_code"), frame.get("changes")) == (3, [ADDED])
    assert snapshot == SNAPSHOT


def test_frame_without_a_snapshot() -> None:
    frame, snapshot = parse_script_frame(script_reply())
    assert frame is not None
    assert (frame.get("changes"), snapshot) == ([], b"")
    frame, _ = parse_script_frame(script_reply().rstrip(b"\n"))
    assert frame is not None


def test_snapshot_without_changes_is_allowed() -> None:
    """只多了一个空目录：没有文件变化，快照还是新的。"""
    frame, snapshot = parse_script_frame(_reply(SNAPSHOT))
    assert frame is not None
    assert snapshot == SNAPSHOT


@pytest.mark.parametrize(
    "change",
    [
        lambda raw: raw[:-1],
        lambda raw: raw + b"x",
        lambda raw: raw.replace(b"\n", b"", 1),
        lambda raw: raw.partition(b"\n")[0],
        lambda raw: b"\n" + raw,
    ],
    ids=["short", "long", "no-newline", "missing", "empty-line"],
)
def test_length_must_match_exactly(change: Callable[[bytes], bytes]) -> None:
    raw = script_reply(changes=[ADDED], snapshot=SNAPSHOT)
    assert parse_script_frame(raw)[0] is not None
    assert _bad(change(raw))


@pytest.mark.parametrize(
    "fields",
    [
        {"exit_code": None},
        {"exit_code": -1},
        {"exit_code": 256},
        {"exit_code": True},
        {"exit_code": "0"},
        {"output": {}},
        {"analysis": {}},
        {"v": 2},
        {"status": "started"},
        {"extra": 1},
        {"blocks": None},
        {"blocks": {}},
        {"blocks": {"workspace": len(SNAPSHOT), "package": 0}},
        {"blocks": {"workspace": True}},
        {"blocks": {"workspace": str(len(SNAPSHOT))}},
        {"stdout": None},
        {"changes": None},
        {"changes": {}},
        {"changes": [None]},
        {"changes": [{"path": "a.txt", "size": 1}]},
        {"changes": [{**ADDED, "kind": "renamed"}]},
        {"changes": [{**ADDED, "kind": ["added"]}]},
        {"changes": [{**ADDED, "size": -1}]},
        {"changes": [{**ADDED, "size": 1.5}]},
        {"changes": [{**ADDED, "size": WORKSPACE_MAX_BYTES + 1}]},
        {"changes": [{**ADDED, "kind": "deleted"}]},
        {"changes": [{**ADDED, "path": "../a.txt"}]},
        {"changes": [{**ADDED, "path": "/a.txt"}]},
        {"changes": [{**ADDED, "path": "\ud800"}]},
        {"changes": [{**ADDED, "path": 1}]},
        {"changes": [ADDED, ADDED]},
        {"changes": [{**ADDED, "path": "b"}, {**ADDED, "path": "a"}]},
        {"changes": [{**ADDED, "path": f"{i:05}"} for i in range(CHANGES_MAX + 1)]},
    ],
)
def test_malformed_fields_are_bad_frames(fields: dict[str, Any]) -> None:
    assert _bad(_reply(SNAPSHOT, **fields))


def test_changes_need_a_snapshot() -> None:
    assert _bad(_reply(changes=[ADDED]))


@pytest.mark.parametrize("code", [PACKAGE_INVALID, WORKSPACE_TOO_LARGE, "TIMEOUT"])
def test_failures_carry_no_workspace(code: str) -> None:
    frame, snapshot = parse_script_frame(_failed(code))
    assert frame is not None
    assert snapshot == b""
    assert parse_script_frame(_failed(code, exit_code=0))[0] is not None
    assert _bad(_failed(code, changes=[ADDED]))
    line, _, _ = _failed(code, blocks={"workspace": len(SNAPSHOT)}).partition(b"\n")
    assert _bad(line + b"\n" + SNAPSHOT)


def test_codes_the_runner_cannot_report() -> None:
    assert _bad(_failed("SANDBOX_BUSY"))
    assert _bad(_failed("RUNTIME_UNAVAILABLE"))


def test_other_kinds_accept_bundle_errors_only_with_a_package() -> None:
    """没带包的执行里出现 PACKAGE_INVALID，是坏帧。"""
    raw = failure_frame(PACKAGE_INVALID)
    assert parse_frame(raw, "function") is None
    assert parse_frame(raw, "function", packaged=True) is not None
    assert parse_frame(script_reply(), "function", packaged=True) is None


def test_read_limits() -> None:
    """脚本的上限够放一块最大的快照；别的执行没有跟着变大。"""
    assert SNAPSHOT_MAX_BYTES < SCRIPT_FRAME_MAX_BYTES < 2 * SNAPSHOT_MAX_BYTES
    assert FRAME_MAX_BYTES < SNAPSHOT_MAX_BYTES
