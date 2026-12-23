"""工作区快照（store-v1.md 8.2、8.4）：解包只收普通文件和目录，打包的字节固定，变化算得对。"""

from __future__ import annotations

import errno
import gzip
import hashlib
import io
import os
import tarfile
from pathlib import Path

import pytest

from runner import packaged, snapshot
from runner.bundle import WORKSPACE_PATH_MAX_BYTES, BundleError
from runner.channel import SetupError
from runner.protocol import (
    OUTPUT_INVALID,
    PACKAGE_INVALID,
    SNAPSHOT_MAX_BYTES,
    WORKSPACE_MAX_DIRS,
    WORKSPACE_MAX_FILES,
    WORKSPACE_TOO_LARGE,
)
from runner.snapshot import FileState, Tree
from tests.package_support import (
    Content,
    build_snapshot,
    build_tar,
    noise,
    read_snapshot,
    tar_member,
)

BLOCK = tarfile.BLOCKSIZE


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "sandbox" / "workspace"
    path.mkdir(parents=True)
    return path


def _fill(root: Path, files: dict[str, Content]) -> None:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name.endswith("/"):
            path.mkdir(exist_ok=True)
        else:
            path.write_bytes(content.encode() if isinstance(content, str) else content)


def _refused(data: bytes, root: Path) -> str:
    """发来的快照不合规、超限、放不下，都是还没开始跑就发现的，一律是 PACKAGE_INVALID。"""
    with pytest.raises(BundleError) as caught:
        snapshot.unpack(data, str(root))
    assert caught.value.code == PACKAGE_INVALID
    assert [path.name for path in root.parent.iterdir()] == ["workspace"]
    return caught.value.message


def _state(content: bytes) -> FileState:
    return FileState(size=len(content), sha256=hashlib.sha256(content).hexdigest())


def _pack(root: Path) -> bytes:
    return snapshot.pack(str(root), snapshot.scan(str(root)))


# ---------------------------------------------------------------- 解包


def test_unpack_restores_files_and_directories(root: Path) -> None:
    files = {"报告/一.txt": "一", "empty/": "", "a.bin": noise(100_000), "zero": ""}
    tree = snapshot.unpack(build_snapshot(files), str(root))
    assert (root / "报告" / "一.txt").read_bytes() == "一".encode()
    assert (root / "empty").is_dir()
    assert (root / "a.bin").read_bytes() == noise(100_000)
    assert tree.files == {
        "报告/一.txt": _state("一".encode()),
        "a.bin": _state(noise(100_000)),
        "zero": _state(b""),
    }
    assert tree.dirs == {"报告", "empty"}


def test_no_snapshot_means_an_empty_workspace(root: Path) -> None:
    assert snapshot.unpack(b"", str(root)) == Tree()
    assert list(root.iterdir()) == []


def test_owner_time_and_mode_are_not_restored(root: Path) -> None:
    member = tar_member("tool", size=1)
    member.mode, member.uid, member.mtime = 0o6777, 0, 1
    snapshot.unpack(gzip.compress(build_tar([(member, b"x")])), str(root))
    info = (root / "tool").stat()
    assert info.st_mode & 0o7000 == 0
    assert info.st_mtime > 1


@pytest.mark.parametrize(
    "path",
    ["/etc/x", "../x", "a/../../x", "./a", "a//b", "a\\b", "c:x", "a\nb", "x" * 1025],
)
def test_bad_paths_are_refused(path: str, root: Path) -> None:
    assert "路径" in _refused(gzip.compress(build_tar([(tar_member(path), b"")])), root)
    assert list(root.iterdir()) == []


def test_names_a_script_may_choose_are_kept(root: Path) -> None:
    """包内路径的层数、每段 100 字节、NFC、忽略大小写重名，都不用来拦脚本自己起的名字。"""
    names = [
        "a/b/c/d/e/f/g/h/i/deep.txt",
        "季度经营分析报告" * 8 + ".docx",
        "cafe\u0301.txt",
    ]
    tree = snapshot.unpack(build_snapshot(dict.fromkeys(names, "x")), str(root))
    assert set(tree.files) == set(names)


@pytest.mark.linux
def test_names_differing_only_in_case_are_kept(root: Path) -> None:
    tree = snapshot.unpack(build_snapshot({"a.txt": "1", "A.txt": "2"}), str(root))
    assert set(tree.files) == {"a.txt", "A.txt"}


@pytest.mark.parametrize(
    "kind",
    [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE, tarfile.FIFOTYPE],
)
def test_links_and_devices_are_refused(kind: bytes, root: Path) -> None:
    member = tar_member("x", kind=kind)
    member.linkname = "a.txt"
    data = gzip.compress(build_tar([(tar_member("a.txt"), b""), (member, b"")]))
    assert "不是普通文件或目录" in _refused(data, root)


@pytest.mark.parametrize(
    "names",
    [["a", "a"], ["a", "a/b"], ["a/b", "a"], ["tmp"]],
)
def test_one_path_cannot_be_two_things(names: list[str], root: Path) -> None:
    """tmp 是运行器建的目录，快照里不能有同名的文件。"""
    _refused(gzip.compress(build_tar([(tar_member(name), b"") for name in names])), root)


@pytest.mark.parametrize("names", [["d", "d"], ["d/a.txt", "d"]])
def test_a_directory_cannot_come_twice(names: list[str], root: Path) -> None:
    """个数的上限按不同的路径数，重名的目录放过去，条目就没有上限。打包时目录总在它的内容前面。"""
    kinds = {"d": tarfile.DIRTYPE}
    entries = [(tar_member(name, kind=kinds.get(name, tarfile.REGTYPE)), b"") for name in names]
    assert "'d' 重名" in _refused(gzip.compress(build_tar(entries)), root)


def test_files_under_tmp_are_unpacked_but_not_tracked(root: Path) -> None:
    (root / "tmp").mkdir()
    tree = snapshot.unpack(build_snapshot({"tmp/in.txt": "x", "a.txt": "y"}), str(root))
    assert (root / "tmp" / "in.txt").read_bytes() == b"x"
    assert set(tree.files) == {"a.txt"}
    assert tree.dirs == frozenset()


# ---------------------------------------------------------------- 坏的归档


def test_plain_text_and_empty_archives(root: Path) -> None:
    assert "读不出来" in _refused(b"not a gzip stream", root)
    assert "读不出来" in _refused(gzip.compress(b""), root)
    assert snapshot.unpack(gzip.compress(build_tar([])), str(root)) == Tree()


def test_truncated_and_changed_streams_are_refused(root: Path) -> None:
    data = build_snapshot({"a.txt": noise(5000)})
    for broken in (data[:-9], data[: len(data) // 2], data[:-8] + bytes(8), data + b"more"):
        with pytest.raises(BundleError) as caught:
            snapshot.unpack(broken, str(root))
        assert caught.value.code == PACKAGE_INVALID
        (root / "a.txt").unlink(missing_ok=True)


def test_broken_header_in_the_middle_does_not_hide_files(root: Path) -> None:
    """tarfile 遇到坏的头会当作归档结束：后面的文件不能就这样悄悄丢掉。"""
    plain = bytearray(build_tar([(tar_member(n, size=1), b"x") for n in ("a", "b", "c")]))
    plain[2 * BLOCK] ^= 1  # 第二个条目的头：每个条目占一个头和一个数据块
    assert "多余的数据" in _refused(gzip.compress(bytes(plain)), root)


def test_data_after_the_end_of_the_archive_is_refused(root: Path) -> None:
    plain = build_tar([(tar_member("a", size=1), b"x")])
    assert "多余的数据" in _refused(gzip.compress(plain + b"tail"), root)
    (root / "a").unlink()
    assert "多余的数据" in _refused(gzip.compress(plain) + gzip.compress(b"tail"), root)


# ---------------------------------------------------------------- 扩展头


def _commented(path: str, size: int) -> tarfile.TarInfo:
    """带着 size 字节注释的条目：注释写在它前面的扩展头里。"""
    member = tar_member(path)
    member.pax_headers = {"comment": "x" * size}
    return member


def test_one_oversized_extended_header_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """扩展头在交出条目之前就整个读进内存：压缩后只有几 KB，解开却能有几十 MiB。"""
    read = 0
    plain_read = gzip.GzipFile.read

    def counted(self: gzip.GzipFile, size: int | None = -1) -> bytes:
        nonlocal read
        chunk = plain_read(self, size)
        read += len(chunk)
        return chunk

    data = gzip.compress(build_tar([(_commented("a.txt", 8 * 1024 * 1024), b"")]))
    monkeypatch.setattr(gzip.GzipFile, "read", counted)
    assert "条目的头太长" in _refused(data, root)
    assert read < 1024 * 1024
    assert list(root.iterdir()) == []


def test_extended_headers_are_limited_one_entry_at_a_time(root: Path) -> None:
    """前面的条目没用完的，不能攒给后面的用。"""
    many = [(tar_member(f"f{index:03}"), b"") for index in range(500)]
    data = gzip.compress(build_tar([*many, (_commented("last.txt", 1024 * 1024), b"")]))
    assert "条目的头太长" in _refused(data, root)


def test_nested_long_names_are_refused(root: Path) -> None:
    """GNU 的长文件名一层套一层，tarfile 每层递归一次。"""
    layer = tar_member("@LongLink", size=2, kind=tarfile.GNUTYPE_LONGNAME)
    layers = (layer.tobuf(tarfile.GNU_FORMAT) + b"x\0".ljust(BLOCK, b"\0")) * 3000
    plain = layers + build_tar([(tar_member("a.txt"), b"")])
    assert "条目的头太长" in _refused(gzip.compress(plain), root)


def test_recursion_inside_tarfile_is_a_bad_snapshot(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deep(*_args: object, **_kwargs: object) -> None:
        raise RecursionError

    monkeypatch.setattr(tarfile, "open", deep)
    assert "读不出来（RecursionError）" in _refused(b"\x1f\x8b", root)


def test_the_longest_path_fits_in_the_allowance() -> None:
    """路径最长时，头、扩展头加上内容末尾的补齐，也不超过每个条目的额度。"""
    path = (
        ("长" * WORKSPACE_PATH_MAX_BYTES)
        .encode()[:WORKSPACE_PATH_MAX_BYTES]
        .decode("utf-8", "ignore")
    )
    header = snapshot._member(path, 1).tobuf(tarfile.PAX_FORMAT)
    assert len(header) > 2 * BLOCK
    assert len(header) + BLOCK <= snapshot.ENTRY_OVERHEAD_BYTES


@pytest.mark.parametrize("count", [1, 19, 20, 21])
def test_reading_ahead_stays_within_the_allowance(count: int, root: Path) -> None:
    """tarfile 一次读 20 块：条目怎么和它错开，合规的快照都不能被当成头太长。"""
    for size in (0, 1, BLOCK, 19 * BLOCK, 20 * BLOCK, 20 * BLOCK + 1):
        files: dict[str, Content] = {f"{size}/{index}": noise(size) for index in range(count)}
        tree = snapshot.unpack(build_snapshot(files), str(root))
        assert set(tree.files) == set(files)


@pytest.mark.linux
def test_longest_paths_round_trip(root: Path, tmp_path: Path) -> None:
    folder = "/".join(["长" * 80] * 4)
    names = [f"{folder}/{'x' * 50}{index:04}" for index in range(100)]
    _fill(root, dict.fromkeys(names, "x"))
    before = snapshot.scan(str(root))
    copy = tmp_path / "copy"
    copy.mkdir()
    assert set(before.files) == set(names)
    assert snapshot.unpack(snapshot.pack(str(root), before), str(copy)) == before


# ---------------------------------------------------------------- 上限


def test_file_count_limit(root: Path) -> None:
    files = {f"f{index}": "" for index in range(WORKSPACE_MAX_FILES)}
    message = _refused(build_snapshot({**files, "one-more": ""}), root)
    assert f"超过 {WORKSPACE_MAX_FILES} 个" in message


def test_file_count_at_the_limit_round_trips(root: Path) -> None:
    files = {f"f{index:04}": "" for index in range(WORKSPACE_MAX_FILES)}
    snapshot.unpack(build_snapshot(files), str(root))
    assert set(read_snapshot(_pack(root))) == set(files)
    (root / "one-more").touch()
    with pytest.raises(BundleError) as caught:
        snapshot.scan(str(root))
    assert caught.value.code == WORKSPACE_TOO_LARGE


def test_directory_count_limit(root: Path) -> None:
    dirs = {f"d{index}/": "" for index in range(WORKSPACE_MAX_DIRS + 1)}
    assert "目录超过" in _refused(build_snapshot(dirs), root)
    assert len(list(root.iterdir())) == WORKSPACE_MAX_DIRS
    (root / "one-more").mkdir()
    with pytest.raises(BundleError, match="目录超过") as caught:
        snapshot.scan(str(root))
    assert caught.value.code == WORKSPACE_TOO_LARGE


def test_total_size_limit(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot, "WORKSPACE_MAX_BYTES", 10)
    snapshot.unpack(build_snapshot({"a": "x" * 6, "b": "x" * 4}), str(root))
    assert set(snapshot.scan(str(root)).files) == {"a", "b"}
    (root / "c").write_bytes(b"x")
    with pytest.raises(BundleError, match="合计超过 10 字节") as caught:
        snapshot.scan(str(root))
    assert caught.value.code == WORKSPACE_TOO_LARGE
    assert "合计超过 10 字节" in _refused(build_snapshot({"d": "x" * 11}), root)
    assert not (root / "d").exists()


def test_stream_that_expands_too_much_is_stopped(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每个条目都没超过自己的额度，合起来还有一个总量的上限。"""
    monkeypatch.setattr(snapshot, "TAR_MAX_BYTES", 1024 * 1024)
    entries = [(_commented(f"f{index}", 8 * 1024), b"") for index in range(200)]
    assert "解开后超过" in _refused(gzip.compress(build_tar(entries)), root)


@pytest.mark.parametrize(
    ("number", "words"),
    [
        (errno.ENOSPC, "放不下"),
        (errno.EDQUOT, "放不下"),
        (errno.EFBIG, "放不下"),
        (errno.ENAMETOOLONG, "太长"),
    ],
)
def test_a_snapshot_the_workspace_cannot_hold_is_refused(
    number: int, words: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> None:
        raise OSError(number, os.strerror(number), "secret-name.txt")

    monkeypatch.setattr(snapshot, "_copy", fail)
    message = _refused(build_snapshot({"a.txt": "a"}), root)
    assert words in message
    assert "secret-name" not in message


def test_other_disk_errors_are_not_blamed_on_the_snapshot(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> None:
        raise OSError(errno.EIO, "input/output error")

    monkeypatch.setattr(snapshot, "_copy", fail)
    with pytest.raises(SetupError, match="写不了"):
        snapshot.unpack(build_snapshot({"a.txt": "a"}), str(root))


def test_compressed_size_limit(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert f"超过 {SNAPSHOT_MAX_BYTES} 字节" in _refused(bytes(SNAPSHOT_MAX_BYTES + 1), root)
    _fill(root, {"a.bin": noise(200_000)})
    monkeypatch.setattr(snapshot, "SNAPSHOT_MAX_BYTES", 100_000)
    with pytest.raises(BundleError, match="压缩后超过") as caught:
        _pack(root)
    assert caught.value.code == WORKSPACE_TOO_LARGE


# ---------------------------------------------------------------- 扫描和打包


def test_scan_lists_files_directories_and_skips_tmp(root: Path) -> None:
    files = {"a.txt": "a", "sub/b.txt": "b", "sub/tmp/c.txt": "c", "tmp/d.txt": "d", "void/": ""}
    _fill(root, files)
    tree = snapshot.scan(str(root))
    assert tree.files == {
        "a.txt": _state(b"a"),
        "sub/b.txt": _state(b"b"),
        "sub/tmp/c.txt": _state(b"c"),
    }
    assert tree.dirs == {"sub", "sub/tmp", "void"}


@pytest.mark.linux
def test_links_and_special_files_are_left_out(root: Path) -> None:
    outside = root.parent / "outside.txt"
    outside.write_text("outside")
    _fill(root, {"a.txt": "a", "real/b.txt": "b"})
    (root / "link.txt").symlink_to(outside)
    (root / "linked-dir").symlink_to(root / "real")
    os.mkfifo(root / "pipe")
    assert set(read_snapshot(_pack(root))) == {"a.txt", "real/", "real/b.txt"}


@pytest.mark.linux
def test_unreadable_files_and_directories_are_still_packed(root: Path) -> None:
    """脚本去掉了自己文件的读权限：属主是同一个用户，加回来再读。"""
    _fill(root, {"locked/a.txt": "a", "b.txt": "b"})
    (root / "b.txt").chmod(0)
    (root / "locked" / "a.txt").chmod(0)
    (root / "locked").chmod(0)
    root.chmod(0o500)
    assert read_snapshot(_pack(root)) == {"b.txt": b"b", "locked/": b"", "locked/a.txt": b"a"}


@pytest.mark.linux
def test_names_that_cannot_be_stored_are_reported(root: Path) -> None:
    with open(os.fsencode(root) + b"/bad-\xff", "wb"):
        pass
    with pytest.raises(BundleError, match="UTF-8") as caught:
        snapshot.scan(str(root))
    assert caught.value.code == OUTPUT_INVALID


@pytest.mark.linux
def test_path_length_limit_applies_when_packing(root: Path) -> None:
    deep = root.joinpath(*["d" * 200] * 6)
    deep.mkdir(parents=True)
    with pytest.raises(BundleError, match=f"超过 {WORKSPACE_PATH_MAX_BYTES} 字节") as caught:
        snapshot.scan(str(root))
    assert caught.value.code == OUTPUT_INVALID


def test_same_content_gives_the_same_bytes(tmp_path: Path) -> None:
    """建的先后、修改时间、权限位不同，内容一样，快照就逐字节相同。"""
    files = {"b/2.txt": "二", "a.txt": "a", "b/1.txt": "一" * 100, "c/": "", "长" * 40: "x"}
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    _fill(first, files)
    _fill(second, dict(reversed(files.items())))
    for path in second.rglob("*"):
        os.utime(path, (1_000_000, 1_000_000))
    (second / "a.txt").chmod(0o400)
    data = _pack(first)
    assert data == _pack(second)
    assert data[4:8] == bytes(4)  # gzip 头里的时间
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        members = archive.getmembers()
    assert {(m.uid, m.gid, m.uname, m.gname) for m in members} == {(0, 0, "", "")}
    assert len({m.mtime for m in members}) == 1


def test_pack_then_unpack_is_lossless(root: Path, tmp_path: Path) -> None:
    _fill(root, {"a.bin": noise(70_000), "x/y/z.txt": "z", "x/empty": "", "void/": ""})
    before = snapshot.scan(str(root))
    copy = tmp_path / "copy"
    copy.mkdir()
    assert snapshot.unpack(snapshot.pack(str(root), before), str(copy)) == before
    assert _pack(copy) == snapshot.pack(str(root), before)


# ---------------------------------------------------------------- 变化


def test_diff_is_sorted_and_uses_content() -> None:
    before = {"b": _state(b"1"), "c": _state(b"1"), "d": _state(b"11"), "e": _state(b"")}
    after = {"a": _state(b"new"), "c": _state(b"1"), "d": _state(b"22"), "e": _state(b"e")}
    assert snapshot.diff(before, after) == [
        {"path": "a", "size": 3, "kind": "added"},
        {"path": "b", "size": 0, "kind": "deleted"},
        {"path": "d", "size": 2, "kind": "modified"},
        {"path": "e", "size": 1, "kind": "modified"},
    ]
    assert snapshot.diff(after, after) == []


def test_capture_returns_nothing_when_nothing_changed(root: Path) -> None:
    data = build_snapshot({"a.txt": "a", "sub/": ""})
    before = snapshot.unpack(data, str(root))
    (root / "tmp").mkdir()
    (root / "tmp" / "scratch").write_text("x")
    os.utime(root / "a.txt", (1_000_000, 1_000_000))
    assert packaged.capture(str(root), before) == ([], b"")


def test_capture_keeps_a_new_empty_directory(root: Path) -> None:
    """只多了一个空目录：没有文件变化可列，但下一次执行还看得到它。"""
    before = snapshot.unpack(build_snapshot({"a.txt": "a"}), str(root))
    (root / "out").mkdir()
    changes, data = packaged.capture(str(root), before)
    assert changes == []
    assert read_snapshot(data) == {"a.txt": b"a", "out/": b""}


def test_capture_after_everything_was_deleted(root: Path) -> None:
    before = snapshot.unpack(build_snapshot({"a.txt": "a"}), str(root))
    (root / "a.txt").unlink()
    changes, data = packaged.capture(str(root), before)
    assert changes == [{"path": "a.txt", "size": 0, "kind": "deleted"}]
    assert read_snapshot(data) == {}
    assert snapshot.unpack(data, str(root)) == Tree()
