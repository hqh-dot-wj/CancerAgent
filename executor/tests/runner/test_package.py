"""运行器自己的解包检查（store-v1.md 3.5、8.2）：不合规的包一个文件都不写，更写不到外面。

docs/api/agentpkg/vectors/archives.json 里归运行器查的几类逐条测一遍；上限和边界在下面补。
"""

from __future__ import annotations

import binascii
import struct
import zipfile
from pathlib import Path
from typing import Any

import pytest

from runner import package
from runner.bundle import BundleError
from runner.protocol import (
    PACKAGE_FILE_MAX_BYTES,
    PACKAGE_INVALID,
    PACKAGE_MAX_BYTES,
    PACKAGE_MAX_ENTRIES,
    PACKAGE_MAX_RATIO,
)
from tests import package_support
from tests.package_support import build_zip, load_cases, patched, zip_info

CASES = load_cases()
# 运行器查的几类问题；别的（扩展名、UTF-8、清单引用的文件）归仓库和平台
RUNNER_CODES = {
    "PACKAGE_ARCHIVE_INVALID",
    "PACKAGE_TOO_LARGE",
    "PACKAGE_PATH_INVALID",
    "PACKAGE_PATH_DUPLICATE",
    "PACKAGE_ENTRY_TYPE_NOT_ALLOWED",
}


def _codes(case: dict[str, Any]) -> set[str]:
    return {issue["code"] for issue in case["issues"]}


REFUSED = [case for case in CASES if _codes(case) & RUNNER_CODES]
ACCEPTED = [case for case in CASES if not _codes(case) & RUNNER_CODES]


def _named(cases: list[dict[str, Any]]) -> Any:
    return pytest.mark.parametrize("case", cases, ids=[case["name"] for case in cases])


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "sandbox" / "pkg"
    path.mkdir(parents=True)
    return path


def _refused(data: bytes, root: Path) -> str:
    """解包被拒；/pkg 里和它的上层都没有多出文件。返回错误说明。"""
    with pytest.raises(BundleError) as caught:
        package.unpack(data, str(root))
    assert caught.value.code == PACKAGE_INVALID
    assert list(root.parent.rglob("*")) == [root]
    return caught.value.message


def _files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


# ---------------------------------------------------------------- 测试向量


def test_vectors_cover_both_sides() -> None:
    assert len(REFUSED) >= 10
    assert len(ACCEPTED) >= 3


@_named(REFUSED)
def test_vectors_the_runner_refuses(case: dict[str, Any], root: Path) -> None:
    _refused(package_support.build_case(case), root)


@_named(ACCEPTED)
def test_vectors_the_runner_unpacks(case: dict[str, Any], root: Path) -> None:
    """合规的包，和只有内容规则不过的包：原样解开。内容规则归仓库和平台，运行器不能比它们更严。"""
    package.unpack(package_support.build_case(case), str(root))
    expected = {
        entry["path"]: package_support._entry_bytes(entry)
        for entry in case["entries"]
        if not entry["path"].endswith("/")
    }
    assert _files(root) == expected


# ---------------------------------------------------------------- 格式


def test_comment_in_the_end_record_is_not_trailing_data(root: Path) -> None:
    """git archive 会把提交号写进 zip 的注释：长度声明了，不算多余的数据。"""
    package.unpack(build_zip({"src/a.py": "x = 1\n"}, comment=b"commit 0000"), str(root))
    assert _files(root) == {"src/a.py": b"x = 1\n"}


def test_end_record_hidden_in_a_comment_is_refused(root: Path) -> None:
    inner = build_zip({"src/a.py": "x = 1\n"})
    data = build_zip({"src/b.py": "x = 2\n"}, comment=inner[-package_support.END_SIZE :])
    assert "中央目录" in _refused(data, root)


def test_data_before_the_archive_is_refused(root: Path) -> None:
    assert "中央目录" in _refused(b"#!stub\n" + build_zip({"a.py": "x"}), root)


def test_split_archives_are_refused(root: Path) -> None:
    data = build_zip({"a.py": "x"})
    disk = len(data) - package_support.END_SIZE + 4
    assert "分卷" in _refused(patched(data, disk, b"\x01\x00"), root)


def test_zip64_locator_before_the_end_record_is_refused(root: Path) -> None:
    """只认签名：zipfile 一看到它，就改用那边写的中央目录，不再用结束记录里写的这一份。"""
    (case,) = (case for case in CASES if case.get("tamper") == "zip64-locator")
    assert "不支持 ZIP64" in _refused(package_support.build_case(case), root)


def test_real_zip64_archives_are_refused(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """条目多到要用 ZIP64 的包，由 zipfile 自己写出来：说明里也讲清是 ZIP64。"""
    monkeypatch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 1)
    data = build_zip({"a.py": "x", "b.py": "x"})
    assert "不支持 ZIP64" in _refused(data, root)


def test_the_directory_zipfile_used_must_be_the_declared_one(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    """不管 zipfile 因为什么读了别处的中央目录，都不解。"""

    class Elsewhere(zipfile.ZipFile):
        def __init__(self, file: Any) -> None:
            super().__init__(file)
            self.start_dir += 1

    data = build_zip({"a.py": "x"})
    monkeypatch.setattr(zipfile, "ZipFile", Elsewhere)
    assert "中央目录" in _refused(data, root)


def test_entry_count_must_match_the_end_record(root: Path) -> None:
    data = build_zip({"a.py": "x"})
    counts = len(data) - package_support.END_SIZE + 8
    assert "条目数" in _refused(patched(data, counts, b"\x02\x00\x02\x00"), root)


def test_changed_content_fails_the_checksum(root: Path) -> None:
    data = build_zip({"a.py": "x = 1\n"}, method=zipfile.ZIP_STORED)
    where = data.index(b"x = 1\n")
    with pytest.raises(BundleError) as caught:
        package.unpack(patched(data, where, b"y"), str(root))
    assert caught.value.code == PACKAGE_INVALID


def test_other_compression_methods_are_refused(root: Path) -> None:
    assert "压缩方式" in _refused(build_zip({"a.py": "x"}, method=zipfile.ZIP_LZMA), root)


def test_second_name_in_an_extra_field_is_refused(root: Path) -> None:
    """Unicode 路径扩展字段（0x7075）能给条目另起一个名字：查的是一个，写的是另一个就糟了。"""
    raw, other = b"a.py", b"b.py"
    extra = struct.pack("<HHBL", 0x7075, 5 + len(other), 1, binascii.crc32(raw)) + other
    info = zip_info("a.py")
    info.extra = extra
    path = root.parent / "extra.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(info, "x")
    data = path.read_bytes()
    path.unlink()
    assert "另有一个名字" in _refused(data, root)


@pytest.mark.parametrize("size", [0, 3, 22, 200])
def test_garbage_is_refused_without_a_crash(size: int, root: Path) -> None:
    assert "不是 zip" in _refused(package_support.noise(size), root)


# ---------------------------------------------------------------- 路径和类型


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/",
        "a//b.py",
        "./a.py",
        "a/./b.py",
        "C:/a.py",
        "c:a.py",
        "a\x00.py",
        "a\n.py",
        "a\x7f.py",
        "a\x85.py",
        "/".join("abcdefghi"),
        "x" * 101 + ".py",
        "测" * 34,
    ],
)
def test_bad_paths_are_refused(path: str, root: Path) -> None:
    assert "路径" in _refused(build_zip({"ok.py": "x", path: "x"}), root)


@pytest.mark.parametrize("path", ["/".join("abcdefgh"), "x" * 100, "测" * 33, "a b/ü（一）.py"])
def test_paths_at_the_limit_are_fine(path: str, root: Path) -> None:
    package.unpack(build_zip({path: "x"}), str(root))
    assert _files(root) == {path: b"x"}


@pytest.mark.parametrize(
    "files",
    [
        {"a": "x", "a/b.py": "x"},
        {"a/b.py": "x", "a": "x"},
        {"docs/": "", "DOCS/": ""},
        {"a.py": "x", "A.PY/": ""},
    ],
)
def test_one_path_cannot_be_two_things(files: dict[str, str], root: Path) -> None:
    _refused(build_zip(files), root)


@pytest.mark.parametrize(
    ("path", "mode"),
    [
        ("link", 0o120777),
        ("pipe", 0o010644),
        ("device", 0o020644),
        ("dir-without-slash", 0o040755),
        ("file-with-slash/", 0o100644),
    ],
)
def test_only_regular_files_and_directories(path: str, mode: int, root: Path) -> None:
    info = zip_info(path, mode)
    target = root.parent / "typed.zip"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr(info, "")
    data = target.read_bytes()
    target.unlink()
    assert "不是普通文件或目录" in _refused(data, root)


def test_entries_without_a_unix_type_are_files(root: Path) -> None:
    """有的打包工具不写类型：按有没有末尾的斜杠判断。"""
    info = zip_info("a.py", 0)
    target = root.parent / "untyped.zip"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr(info, "x")
    package.unpack(target.read_bytes(), str(root))
    assert _files(root) == {"a.py": b"x"}


# ---------------------------------------------------------------- 上限


def _loose(size: int) -> bytes:
    """压缩比十倍上下的内容：每 2000 字节里 200 个压不动。"""
    stiff = package_support.noise(200 * 64)
    block = b"".join(stiff[start : start + 200] + bytes(1800) for start in range(0, 12800, 200))
    return (block * (size // len(block) + 1))[:size]


def test_entry_count_limit(root: Path) -> None:
    files = {f"src/m{index}.py": "" for index in range(PACKAGE_MAX_ENTRIES)}
    assert f"超过 {PACKAGE_MAX_ENTRIES} 个" in _refused(build_zip({**files, "z.py": ""}), root)
    package.unpack(build_zip(files), str(root))
    assert len(_files(root)) == PACKAGE_MAX_ENTRIES


def test_single_file_limit(root: Path) -> None:
    over = build_zip({"a.txt": _loose(PACKAGE_FILE_MAX_BYTES + 1)})
    assert f"超过 {PACKAGE_FILE_MAX_BYTES} 字节" in _refused(over, root)


def test_total_size_limit(root: Path) -> None:
    """四个 8 MiB 的文件正好 32 MiB，再多一个字节就不行。"""
    content = _loose(PACKAGE_FILE_MAX_BYTES)
    files: dict[str, str | bytes] = {f"{index}.txt": content for index in range(4)}
    assert "合计超过" in _refused(build_zip({**files, "more.txt": "x"}), root)
    package.unpack(build_zip(files), str(root))
    assert sum(len(data) for data in _files(root).values()) == 4 * PACKAGE_FILE_MAX_BYTES


def test_archive_size_limit(root: Path) -> None:
    assert "超过" in _refused(bytes(PACKAGE_MAX_BYTES + 1), root)


@pytest.mark.parametrize(
    ("size", "compressed", "allowed"),
    [
        (100 * PACKAGE_MAX_RATIO, 100, True),
        (100 * PACKAGE_MAX_RATIO + 1, 100, False),
        (0, 0, True),
        (1, 0, False),
    ],
)
def test_ratio_limit_is_per_entry(size: int, compressed: int, allowed: bool) -> None:
    info = zip_info("a.txt")
    info.file_size, info.compress_size = size, compressed
    if allowed:
        package._check_size(info, "a.txt", is_dir=False)
        return
    with pytest.raises(BundleError, match="压缩比"):
        package._check_size(info, "a.txt", is_dir=False)


def test_directories_cannot_carry_content(root: Path) -> None:
    assert "带着内容" in _refused(build_zip({"a/": "hidden"}), root)


# ---------------------------------------------------------------- 技能目录


def test_skill_dir_is_the_only_directory(root: Path) -> None:
    package.unpack(package_support.skill_package({"run.py": ""}), str(root))
    expected = root / "skills" / package_support.SKILL
    assert Path(package.skill_dir(str(root))) == expected


@pytest.mark.parametrize(
    "files",
    [
        {"src/a.py": ""},
        {"skills/readme.md": ""},
        {"skills/a/SKILL.md": "", "skills/b/SKILL.md": ""},
        {"skills/a/SKILL.md": "", "skills/readme.md": ""},
    ],
)
def test_skills_must_hold_exactly_one_directory(files: dict[str, str], root: Path) -> None:
    package.unpack(build_zip(files), str(root))
    with pytest.raises(BundleError, match="恰好有一个目录") as caught:
        package.skill_dir(str(root))
    assert caught.value.code == PACKAGE_INVALID
