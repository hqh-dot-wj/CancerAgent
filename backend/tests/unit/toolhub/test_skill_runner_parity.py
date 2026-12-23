"""平台和 executor 各写一份的规则、格式对得上（docs/design/store-v1.md 8.2、8.4）。

- 快照：一边打包，另一边解得开，内容一样时连字节都一样；
- 工作区的路径、命令行参数的规则和上限两边一致：平台放行的，executor 一定收。

直接用仓库里 executor/runner 的代码，文件写在 pytest 的临时目录里。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.toolhub.packages.operations import SCRIPT_ARG_MAX_LENGTH, SCRIPT_ARGS_MAX
from app.toolhub.skills import paths, snapshot
from app.toolhub.skills.arguments import script_input
from app.toolhub.skills.errors import SkillArgumentsError
from app.toolhub.skills.snapshot import Workspace, pack, unpack
from tests.helpers.executor_runner import runner_module

pytestmark = pytest.mark.unit

LONG = "长文件名" * 12 + ".txt"  # 144 字节，要用 tar 的扩展头


def _workspace() -> Workspace:
    workspace = Workspace(dirs={"empty"})
    workspace.write("outputs/周报.txt", "你好".encode())
    workspace.write("data/raw/big.bin", b"\0" * 100_000)
    workspace.write(f"data/{LONG}", b"long")
    return workspace


def _on_disk(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


# ---------------------------------------------------------------- 快照


def test_the_runner_opens_what_the_platform_packed(tmp_path: Path) -> None:
    runner = runner_module("snapshot")
    workspace = _workspace()
    workspace.write("tmp/note.txt", b"temporary")

    tree = runner.unpack(pack(workspace), str(tmp_path))

    assert _on_disk(tmp_path) == workspace.files  # tmp 下的也给脚本用
    kept = workspace.without_tmp()
    assert (tree.files.keys(), set(tree.dirs)) == (kept.files.keys(), kept.dirs)


def test_the_platform_opens_what_the_runner_packed(tmp_path: Path) -> None:
    """一次执行：解开、改文件、打包，平台读到的就是改过的。"""
    runner = runner_module("snapshot")
    workspace = _workspace()
    before = runner.unpack(pack(workspace), str(tmp_path))
    (tmp_path / "outputs" / "周报.txt").write_bytes(b"changed")
    (tmp_path / "outputs" / "新.csv").write_bytes(b"a,b\n")
    (tmp_path / "data" / "raw" / "big.bin").unlink()
    (tmp_path / "tmp").mkdir()
    (tmp_path / "tmp" / "cache").write_bytes(b"temporary")

    after = runner.scan(str(tmp_path))
    opened = unpack(runner.pack(str(tmp_path), after))

    assert opened.files == {
        "outputs/周报.txt": b"changed",
        "outputs/新.csv": b"a,b\n",
        f"data/{LONG}": b"long",
    }
    assert opened.dirs == {"empty", "outputs", "data", "data/raw"}
    changes = [(item["kind"], item["path"]) for item in runner.diff(before.files, after.files)]
    assert changes == [
        ("deleted", "data/raw/big.bin"),
        ("modified", "outputs/周报.txt"),
        ("added", "outputs/新.csv"),
    ]


def test_both_sides_pack_the_same_bytes(tmp_path: Path) -> None:
    runner = runner_module("snapshot")
    data = pack(_workspace())

    runner.unpack(data, str(tmp_path))

    assert runner.pack(str(tmp_path), runner.scan(str(tmp_path))) == data


# ---------------------------------------------------------------- 规则和上限


def test_the_limits_are_the_same() -> None:
    protocol, bundle = runner_module("protocol"), runner_module("bundle")

    assert snapshot.SNAPSHOT_MAX_BYTES == protocol.SNAPSHOT_MAX_BYTES
    assert snapshot.WORKSPACE_MAX_BYTES == protocol.WORKSPACE_MAX_BYTES
    assert snapshot.WORKSPACE_MAX_FILES == protocol.WORKSPACE_MAX_FILES
    assert snapshot.WORKSPACE_MAX_DIRS == protocol.WORKSPACE_MAX_DIRS
    assert bundle.WORKSPACE_PATH_MAX_BYTES == paths.PATH_MAX_BYTES
    assert protocol.WORKSPACE_DIR == paths.WORKSPACE_ROOT
    assert runner_module("snapshot").TMP_NAME == paths.TMP_NAME
    assert (protocol.SCRIPT_MAX_ARGS, protocol.SCRIPT_ARG_MAX_BYTES) == (
        SCRIPT_ARGS_MAX,
        SCRIPT_ARG_MAX_LENGTH,
    )


@pytest.mark.parametrize(
    "path",
    [
        "a.txt",
        "outputs/周报.docx",
        "a b/c'd",
        "é.txt",  # 不是 NFC 的也收
        ".hidden/..x",
        "/".join(["d"] * 300),
        "x" * 1024,
        "x" * 1025,
        "长" * 342,  # 1026 字节
        "",
        "/a",
        "a/",
        "a//b",
        "./a",
        "a/../b",
        "..",
        "a\\b",
        "C:/a",
        "c:a",
        "a\tb",
        "a\x7fb",
        "a\x85b",
        "a\ud800b",
    ],
)
def test_the_path_rules_are_the_same(path: str) -> None:
    assert paths.path_problem(path) == runner_module("bundle").workspace_path_problem(path)


@pytest.mark.parametrize(
    "arg", ["", "a b", "--name=值", "x" * 4096, "x" * 4097, "长" * 1366, "a\x00b", "\ud800"]
)
def test_an_argument_is_refused_by_both_or_neither(arg: str) -> None:
    refused = runner_module("request").arg_problem(arg) is not None
    try:
        script_input({"args": [arg]})
        accepted = True
    except SkillArgumentsError:
        accepted = False

    assert accepted is not refused
