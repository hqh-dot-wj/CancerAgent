"""脚本的结果帧（docs/design/store-v1.md 8.2）：一行 JSON，后面可以跟一块新的工作区快照。

- JSON 里比别的结果帧多 exit_code、changes、blocks；blocks.workspace 是快照的字节数，
  和后面实际跟着的字节数不符就是坏帧；
- 失败的执行没有快照，也没有变化。有变化就一定有快照；只多了、少了空目录时有快照、没有变化；
- 快照原样交给平台，这里不解开看：下一次执行时由运行器重新查；
- changes 里的路径返回前脱敏。快照里的文件不脱敏，也不进日志。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from app.frame import (
    FRAME_KEYS,
    FRAME_MAX_BYTES,
    PACKAGED_ERROR_CODES,
    STATUS_FAILED,
    UTF8_ESCAPE_WORST,
    is_int,
    load_frame,
)
from app.generated.executor.v1 import executor_pb2
from app.jsonsafe import utf8_text
from app.redact import Redactor
from runner.bundle import WORKSPACE_PATH_MAX_BYTES, workspace_path_problem
from runner.protocol import (
    OUTPUT_MAX_BYTES,
    SNAPSHOT_MAX_BYTES,
    WORKSPACE_MAX_BYTES,
    WORKSPACE_MAX_FILES,
    RunnerResult,
)

LINE_END = b"\n"
SCRIPT_FRAME_KEYS = FRAME_KEYS | {"exit_code", "changes", "blocks"}
CHANGE_KINDS = frozenset({"added", "modified", "deleted"})
DELETED = "deleted"
EXIT_CODE_MAX = 255
CHANGES_MAX = 2 * WORKSPACE_MAX_FILES  # 原来的全删掉，又写满新的
CHANGE_OVERHEAD_BYTES = 128  # 一项变化里路径以外的部分
# 读脚本的结果帧的上限：没有返回值，多了变化和快照
SCRIPT_FRAME_MAX_BYTES = (
    FRAME_MAX_BYTES
    - OUTPUT_MAX_BYTES * UTF8_ESCAPE_WORST
    + CHANGES_MAX * (WORKSPACE_PATH_MAX_BYTES * UTF8_ESCAPE_WORST + CHANGE_OVERHEAD_BYTES)
    + SNAPSHOT_MAX_BYTES
)


def _change_ok(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != {"path", "size", "kind"}:
        return False
    path, size, kind = value["path"], value["size"], value["kind"]
    if not isinstance(path, str) or workspace_path_problem(path) is not None:
        return False
    if not isinstance(kind, str) or kind not in CHANGE_KINDS:
        return False
    return is_int(size) and 0 <= size <= (0 if kind == DELETED else WORKSPACE_MAX_BYTES)


def _changes_ok(value: object) -> bool:
    """每一项的形状都对，并且按路径排好序、不重复。"""
    if not isinstance(value, list) or len(value) > CHANGES_MAX:
        return False
    if not all(_change_ok(item) for item in value):
        return False
    paths = [item["path"] for item in value]
    return all(before < after for before, after in zip(paths, paths[1:], strict=False))


def _exit_code_ok(frame: Mapping[str, object]) -> bool:
    """成功的一定有退出码；失败的只有跑完了才有（比如工作区超限）。"""
    code = frame["exit_code"]
    if code is None:
        return frame["status"] == STATUS_FAILED
    return is_int(code) and 0 <= code <= EXIT_CODE_MAX


def _snapshot_ok(frame: Mapping[str, object], size: int) -> bool:
    """声明的长度和实际的一致；失败的没有快照和变化，有变化就要有快照。"""
    blocks = frame["blocks"]
    if not isinstance(blocks, dict) or set(blocks) != {"workspace"}:
        return False
    declared = blocks["workspace"]
    if not is_int(declared) or declared != size or size > SNAPSHOT_MAX_BYTES:
        return False
    if frame["status"] == STATUS_FAILED:
        return size == 0 and not frame["changes"]
    return size > 0 or not frame["changes"]


def parse_script_frame(raw: bytes) -> tuple[RunnerResult | None, bytes]:
    """把 stdout 上读到的字节拆成（结果帧，快照）；不合协议时是 (None, b"")。"""
    line, _, snapshot = raw.partition(LINE_END)
    frame = load_frame(line, keys=SCRIPT_FRAME_KEYS, codes=PACKAGED_ERROR_CODES)
    if frame is None or frame["output"] is not None or frame["analysis"] is not None:
        return None, b""
    well_formed = _changes_ok(frame["changes"]) and _exit_code_ok(frame)
    if not well_formed or not _snapshot_ok(frame, len(snapshot)):
        return None, b""
    return cast(RunnerResult, frame), snapshot


def add_script_result(
    response: executor_pb2.ExecuteResponse,
    frame: RunnerResult,
    snapshot: bytes,
    redactor: Redactor,
) -> None:
    """把退出码、变化和快照填进响应。没有退出码时留 0，看 error_code 就知道没跑完。"""
    response.exit_code = frame.get("exit_code") or 0
    response.workspace = snapshot
    response.changes.extend(
        executor_pb2.WorkspaceChange(
            path=utf8_text(redactor.redact(change["path"])),
            size=change["size"],
            kind=change["kind"],
        )
        for change in frame.get("changes", [])
    )
