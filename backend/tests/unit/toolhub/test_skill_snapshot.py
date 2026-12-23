"""工作区快照的读写（docs/design/store-v1.md 8.2、8.4、10.1，app/toolhub/skills/snapshot.py）。

坏的快照都在测试里现造：截断、改一个字节、放进不合规的条目。和 executor 的实现对不对得上，在
test_skill_runner_parity.py 里测。
"""

from __future__ import annotations

import gzip
import hashlib
import io
import tarfile
import tracemalloc
from collections.abc import Callable, Mapping

import pytest

from app.toolhub.skills.errors import (
    SkillArgumentsError,
    SnapshotInvalidError,
    WorkspaceTooLargeError,
)
from app.toolhub.skills.snapshot import (
    SNAPSHOT_MAX_BYTES,
    WORKSPACE_MAX_BYTES,
    WORKSPACE_MAX_DIRS,
    WORKSPACE_MAX_FILES,
    Workspace,
    check_usage,
    count_files,
    pack,
    read_files,
    unpack,
)

pytestmark = pytest.mark.unit

LONG_NAME = "很长的文件名" * 12 + ".txt"  # 超过 tar 头里的 100 字节，要用扩展头

type Entry = tuple[tarfile.TarInfo, bytes]


def _file(path: str, content: bytes = b"x", **fields: object) -> Entry:
    member = tarfile.TarInfo(path)
    member.size = len(content)
    for name, value in fields.items():
        setattr(member, name, value)
    return member, content


def _special(path: str, kind: bytes, linkname: str = "") -> Entry:
    member = tarfile.TarInfo(path)
    member.type, member.linkname = kind, linkname
    return member, b""


def _tar(*entries: Entry) -> bytes:
    """按给定的条目写，不检查路径和类型。"""
    sink = io.BytesIO()
    with tarfile.open(fileobj=sink, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for member, content in entries:
            archive.addfile(member, io.BytesIO(content) if member.isreg() else None)
    return sink.getvalue()


def _snapshot(*entries: Entry) -> bytes:
    return gzip.compress(_tar(*entries), mtime=0)


def _dirs(count: int, **fields: object) -> list[Entry]:
    """count 个不同的目录。"""
    entries = [_special(f"d{index}", tarfile.DIRTYPE) for index in range(count)]
    for member, _content in entries:
        for name, value in fields.items():
            setattr(member, name, value)
    return entries


def _nested_long_names(levels: int) -> bytes:
    """一层套一层的长文件名头（GNU 格式），后面还没有条目。"""
    head = tarfile.TarInfo("././@LongLink")
    head.type, head.size = tarfile.GNUTYPE_LONGNAME, 4
    return (head.tobuf(tarfile.GNU_FORMAT) + b"abc".ljust(tarfile.BLOCKSIZE, b"\0")) * levels


def _sample() -> Workspace:
    workspace = Workspace(dirs={"empty"})
    workspace.write("outputs/周报.txt", "你好".encode())
    workspace.write("data/raw/big.bin", b"\0" * 200_000)
    workspace.write(f"data/{LONG_NAME}", b"long")
    workspace.write("none.txt", b"")
    return workspace


# ---------------------------------------------------------------- 往返


def test_a_snapshot_keeps_files_and_empty_directories() -> None:
    sample = _sample()

    snapshot = sample.snapshot()
    opened = unpack(snapshot.data)

    assert (opened.files, opened.dirs) == (sample.files, sample.dirs)
    assert opened.dirs == {"empty", "outputs", "data", "data/raw"}
    assert snapshot.file_count == count_files(snapshot.data) == 4


def test_the_same_content_packs_to_the_same_bytes() -> None:
    first, second = Workspace(), Workspace()
    for path in ("b.txt", "a/c.txt"):
        first.write(path, path.encode())
    for path in ("a/c.txt", "b.txt"):
        second.write(path, path.encode())

    assert pack(first) == pack(second)


def test_only_the_wanted_files_are_kept() -> None:
    data = _sample().snapshot().data

    found = read_files(data, lambda path: path.startswith("outputs/"))

    assert found == {"outputs/周报.txt": "你好".encode()}


def test_no_snapshot_is_an_empty_workspace() -> None:
    assert unpack(b"") == Workspace()
    assert count_files(b"") == 0


def test_writing_over_a_directory_or_below_a_file_is_refused() -> None:
    workspace = _sample()

    with pytest.raises(SkillArgumentsError, match="'data' 是目录"):
        workspace.write("data", b"")
    with pytest.raises(SkillArgumentsError, match="'none.txt/a' 的上级目录在工作区里是文件"):
        workspace.write("none.txt/a", b"")

    workspace.write("none.txt", b"new")
    assert workspace.files["none.txt"] == b"new"


def test_the_temporary_directory_can_be_left_out() -> None:
    workspace = _sample()
    workspace.write("tmp/a/b.txt", b"x")
    workspace.write("tmp.txt", b"x")

    kept = workspace.without_tmp()

    assert "tmp.txt" in kept.files
    assert not [path for path in (*kept.files, *kept.dirs) if path.split("/")[0] == "tmp"]


# ---------------------------------------------------------------- 不合规的快照


def _flipped(data: bytes, index: int) -> bytes:
    changed = bytearray(data)
    changed[index] ^= 0x01
    return bytes(changed)


GOOD = _sample().snapshot().data
LONG_HEADER = _file("a.txt", pax_headers={"comment": "x" * 100_000})
BROKEN: Mapping[str, Callable[[], bytes]] = {
    "不是 gzip": lambda: b"not a snapshot",
    "解开不是 tar": lambda: gzip.compress(b"x" * 2048),
    "截断": lambda: GOOD[: len(GOOD) // 2],
    "校验和不对": lambda: _flipped(GOOD, len(GOOD) - 6),
    "归档后面有多余的数据": lambda: gzip.compress(_tar(_file("a.txt")) + b"extra"),
    "接了第二段 gzip": lambda: _snapshot(_file("a.txt")) + _snapshot(_file("b.txt")),
    "重名的文件": lambda: _snapshot(_file("a.txt"), _file("a.txt")),
    "文件又是目录": lambda: _snapshot(_file("a"), _file("a/b.txt")),
    "目录又是文件": lambda: _snapshot(_file("a/b.txt"), _file("a")),
    "占用临时目录的名字": lambda: _snapshot(_file("tmp")),
    "符号链接": lambda: _snapshot(_file("a.txt"), _special("b", tarfile.SYMTYPE, "a.txt")),
    "硬链接": lambda: _snapshot(_file("a.txt"), _special("b", tarfile.LNKTYPE, "a.txt")),
    "管道": lambda: _snapshot(_special("pipe", tarfile.FIFOTYPE)),
    "扩展头太长": lambda: _snapshot(LONG_HEADER),
    "重名的目录": lambda: _snapshot(*_dirs(1), *_dirs(1)),
    # 前面的条目没用完的额度不能攒下来，给后面的扩展头用
    "收过条目以后扩展头太长": lambda: _snapshot(*_dirs(40), LONG_HEADER),
    "长文件名套了几百层": lambda: gzip.compress(
        _tar(*_dirs(150))[: 150 * tarfile.BLOCKSIZE] + _nested_long_names(400) + _tar(_file("a"))
    ),
}


@pytest.mark.parametrize("name", BROKEN)
def test_a_broken_snapshot_is_refused_as_a_whole(name: str) -> None:
    data = BROKEN[name]()

    with pytest.raises(SnapshotInvalidError, match="^工作区的快照不合规："):
        unpack(data)
    with pytest.raises(SnapshotInvalidError):
        count_files(data)


@pytest.mark.parametrize(
    "path", ["../a.txt", "/a.txt", "a//b.txt", "a/./b.txt", "C:a.txt", "a\\b.txt", "a\nb.txt"]
)
def test_a_path_out_of_the_workspace_is_refused(path: str) -> None:
    with pytest.raises(SnapshotInvalidError, match="有一条路径"):
        unpack(_snapshot(_file("ok.txt"), _file(path)))


# ---------------------------------------------------------------- 上限


def test_too_many_files_or_directories_are_refused() -> None:
    files = [_file(f"{index}.txt", b"") for index in range(WORKSPACE_MAX_FILES + 1)]
    dirs = _dirs(WORKSPACE_MAX_DIRS + 1)

    assert len(unpack(_snapshot(*files[:-1], *dirs[:-1])).files) == WORKSPACE_MAX_FILES
    with pytest.raises(WorkspaceTooLargeError, match="文件超过 1000 个"):
        unpack(_snapshot(*files))
    with pytest.raises(WorkspaceTooLargeError, match="目录超过 1000 个"):
        unpack(_snapshot(*dirs))


def test_too_much_content_is_refused_before_it_is_read() -> None:
    """声明的大小超过上限就停：后面没有内容也一样，不会先去读。"""
    huge = tarfile.TarInfo("a.bin")
    huge.size = WORKSPACE_MAX_BYTES + 1

    with pytest.raises(WorkspaceTooLargeError, match="文件合计超过 64 MiB"):
        unpack(gzip.compress(huge.tobuf(tarfile.PAX_FORMAT)))


def test_the_headers_of_earlier_entries_do_not_pile_up_in_memory() -> None:
    """tarfile 默认把读过的条目都留着，连同它们的扩展头。"""
    headers = {f"k{index:03}": "" for index in range(300)}

    def peak(count: int) -> int:
        data = _snapshot(*_dirs(count, pax_headers=headers))
        tracemalloc.start()
        try:
            assert len(unpack(data).dirs) == count
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    assert peak(100) < 2 * peak(10)


def test_a_snapshot_over_16_mib_is_refused_on_both_sides() -> None:
    noise = hashlib.shake_256(b"noise").digest(SNAPSHOT_MAX_BYTES + 1)  # 压不小的内容
    workspace = Workspace()
    workspace.write("a.bin", noise)

    with pytest.raises(WorkspaceTooLargeError, match="压缩后超过 16 MiB"):
        pack(workspace)
    with pytest.raises(WorkspaceTooLargeError, match="快照超过 16 MiB"):
        unpack(noise)


def test_the_limits_can_be_checked_by_sizes_alone() -> None:
    check_usage([WORKSPACE_MAX_BYTES], WORKSPACE_MAX_DIRS)

    with pytest.raises(WorkspaceTooLargeError):
        check_usage([WORKSPACE_MAX_BYTES, 1])
    with pytest.raises(WorkspaceTooLargeError):
        check_usage([], WORKSPACE_MAX_DIRS + 1)
