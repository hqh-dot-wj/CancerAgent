"""带包的执行的测试公共件：现造压缩包和工作区快照（docs/design/store-v1.md 3.5、8.2）。

坏的压缩包都在这里按 docs/api/agentpkg/vectors/archives.json 的条目和 tamper 现造，
只改最少的几个字节，用来证明解包检查拦得住。
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import struct
import tarfile
import warnings
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from app.generated.executor.v1 import executor_pb2

# 在 Linux 容器里跑时，把仓库的 docs 挂到 /docs（tests 的上两级是 /）
VECTORS = (
    Path(__file__).resolve().parents[2] / "docs" / "api" / "agentpkg" / "vectors" / "archives.json"
)

UNIX = 3  # create_system：外部属性里有 Unix 的类型和权限
FILE_MODE = 0o100644
DIR_MODE = 0o040755
LOCAL_FLAGS = 6  # 本地文件头、中央目录里几个字段的偏移
LOCAL_NAME = 30
CENTRAL_FLAGS = 8
CENTRAL_SIZE = 24
END_SIZE = 22
END_CENTRAL_OFFSET = 16
ONE_GIB = 1024**3
ZIP64_LOCATOR = b"PK\x06\x07" + bytes(16)  # ZIP64 的定位记录：签名，后面的字段都是 0

SKILL = "demo-skill"
SKILL_ROOT = f"skills/{SKILL}"

Content = str | bytes


def _bytes(content: Content) -> bytes:
    return content.encode("utf-8") if isinstance(content, str) else content


def noise(size: int, seed: bytes = b"test") -> bytes:
    """压不动的内容；同一个 seed 每次都一样。"""
    return hashlib.shake_256(seed).digest(size)


def zip_info(path: str, mode: int | None = None) -> zipfile.ZipInfo:
    """路径原样写进文件头：ZipInfo 的构造函数在 Windows 上会把反斜杠换掉。"""
    info = zipfile.ZipInfo("x", date_time=(2026, 1, 1, 0, 0, 0))
    info.filename = path
    info.create_system = UNIX
    default = DIR_MODE if path.endswith("/") else FILE_MODE
    info.external_attr = (mode if mode is not None else default) << 16
    return info


def build_zip(
    files: Mapping[str, Content], *, method: int = zipfile.ZIP_DEFLATED, comment: bytes = b""
) -> bytes:
    """按 路径 → 内容 打一个包；路径以 / 结尾的是目录。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.comment = comment
        for path, content in files.items():
            archive.writestr(zip_info(path), _bytes(content), compress_type=method)
    return buffer.getvalue()


# ---------------------------------------------------------------- 测试向量


def load_cases() -> list[dict[str, Any]]:
    cases = json.loads(VECTORS.read_text(encoding="utf-8"))["cases"]
    assert isinstance(cases, list)
    return cases


def _entry_bytes(entry: Mapping[str, Any]) -> bytes:
    if "base64" in entry:
        return base64.b64decode(entry["base64"])
    if "fill" in entry:
        return bytes([entry["fill"]["byte"]]) * int(entry["fill"]["count"])
    return str(entry.get("text", "")).encode("utf-8")


def _build_entries(entries: Sequence[Mapping[str, Any]], *, last_comment: bytes = b"") -> bytes:
    """last_comment 是最后一个条目在中央目录里的注释，紧挨在结束记录前面。"""
    buffer = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buffer, "w") as archive:
        warnings.simplefilter("ignore", UserWarning)  # 故意写两遍同名的条目
        for entry in entries:
            mode = int(entry["mode"], 8) if "mode" in entry else None
            info = zip_info(entry["path"], mode)
            info.comment = last_comment if entry is entries[-1] else b""
            archive.writestr(info, _entry_bytes(entry), compress_type=zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


def central_offset(data: bytes) -> int:
    """没有注释的 zip 里，中央目录的偏移，也就是第一个条目在里面的位置。"""
    start = len(data) - END_SIZE + END_CENTRAL_OFFSET
    return int(struct.unpack_from("<L", data, start)[0])


def patched(data: bytes, offset: int, piece: bytes) -> bytes:
    return data[:offset] + piece + data[offset + len(piece) :]


def _rename_local(data: bytes) -> bytes:
    letter = b"x" if data[LOCAL_NAME : LOCAL_NAME + 1] != b"x" else b"y"
    return patched(data, LOCAL_NAME, letter)


def _mark_encrypted(data: bytes) -> bytes:
    central = central_offset(data) + CENTRAL_FLAGS
    once = patched(data, LOCAL_FLAGS, bytes([data[LOCAL_FLAGS] | 1]))
    return patched(once, central, bytes([data[central] | 1]))


def _declare_one_gib(data: bytes) -> bytes:
    return patched(data, central_offset(data) + CENTRAL_SIZE, struct.pack("<L", ONE_GIB))


TAMPER: dict[str, Callable[[bytes], bytes]] = {
    "trailing-data": lambda data: data + b"tail",
    "local-name-mismatch": _rename_local,
    "declared-size": _declare_one_gib,
    "encrypted-flag": _mark_encrypted,
    "not-a-zip": lambda _: b"just some plain text, not an archive\n",
}


def build_case(case: Mapping[str, Any]) -> bytes:
    """按一条向量造出压缩包。"""
    entries = list(case["entries"])
    tamper = case.get("tamper")
    if tamper == "duplicate-entry":
        return _build_entries([*entries, entries[0]])
    if tamper == "zip64-locator":
        return _build_entries(entries, last_comment=ZIP64_LOCATOR)
    data = _build_entries(entries)
    return TAMPER[tamper](data) if tamper else data


# ---------------------------------------------------------------- 工作区快照


def tar_member(path: str, *, size: int = 0, kind: bytes = tarfile.REGTYPE) -> tarfile.TarInfo:
    member = tarfile.TarInfo(path)
    member.size = size
    member.type = kind
    return member


def build_tar(entries: Sequence[tuple[tarfile.TarInfo, bytes]]) -> bytes:
    """没压缩的 tar。"""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for member, content in entries:
            archive.addfile(member, io.BytesIO(content))
    return buffer.getvalue()


def build_snapshot(files: Mapping[str, Content]) -> bytes:
    """按 路径 → 内容 打一份快照；路径以 / 结尾的是目录。"""
    entries: list[tuple[tarfile.TarInfo, bytes]] = []
    for path, content in files.items():
        data = _bytes(content)
        kind = tarfile.DIRTYPE if path.endswith("/") else tarfile.REGTYPE
        entries.append((tar_member(path.rstrip("/"), size=len(data), kind=kind), data))
    return gzip.compress(build_tar(entries), mtime=0)


def read_snapshot(data: bytes) -> dict[str, bytes]:
    """快照里的文件；目录写成 路径/ → 空。"""
    found: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive:
            if member.isdir():
                found[f"{member.name}/"] = b""
                continue
            source = archive.extractfile(member)
            assert source is not None
            found[member.name] = source.read()
    return found


# ---------------------------------------------------------------- 执行请求


def skill_package(scripts: Mapping[str, Content], **files: Content) -> bytes:
    """一个技能包：scripts 是 scripts/ 下的文件名 → 内容。"""
    entries: dict[str, Content] = {
        "manifest.json": "{}",
        f"{SKILL_ROOT}/SKILL.md": f"---\nname: {SKILL}\ndescription: 测试用\n---\n",
    }
    entries.update({f"{SKILL_ROOT}/scripts/{name}": text for name, text in scripts.items()})
    entries.update({f"{SKILL_ROOT}/{name}": text for name, text in files.items()})
    return build_zip(entries)


def function_package(sources: Mapping[str, Content]) -> bytes:
    """一个函数包：sources 是 src/ 下的文件名 → 内容。"""
    entries: dict[str, Content] = {"manifest.json": "{}"}
    entries.update({f"src/{name}": text for name, text in sources.items()})
    return build_zip(entries)


def package_fields(package: bytes) -> dict[str, Any]:
    return {"package": package, "package_sha256": hashlib.sha256(package).hexdigest()}


def script_fields(package: bytes, script: str = "scripts/run.py", **fields: Any) -> dict[str, Any]:
    """SCRIPT 请求里和默认的执行请求不一样的字段。"""
    return {
        "kind": executor_pb2.EXECUTION_KIND_SCRIPT,
        "source": "",
        "entry": "",
        "script": script,
        **package_fields(package),
        **fields,
    }


def function_fields(package: bytes, entry: str, **fields: Any) -> dict[str, Any]:
    """带包的 FUNCTION 请求里和默认的执行请求不一样的字段。"""
    return {
        "kind": executor_pb2.EXECUTION_KIND_FUNCTION,
        "source": "",
        "entry": entry,
        **package_fields(package),
        **fields,
    }
