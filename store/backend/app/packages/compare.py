"""和上一个已发布版本比：权限、文件、一个文件逐行的差异（docs/design/store-v1.md 4.7）。"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts.deps import CurrentAccount
from app.errors import bad_request, not_found
from app.packages.access import VersionLabel, find_base_version, find_version
from app.packages.diffs import diff_lines
from app.packages.files import (
    TEXT_MAX_BYTES,
    download_artifacts,
    file_not_found,
    require_inspected,
    unpack,
)
from app.packages.rules import (
    list_package_files,
    permission_changes,
    read_package_file,
    read_package_files,
)
from app.packages.schemas import (
    ChangesOut,
    DiffLine,
    FileChangeKind,
    FileChangeOut,
    FileDiffOut,
    PermissionChangeOut,
)
from app.packages.tables import PackageVersionTable
from app.storage import PackageStorage


@dataclass(frozen=True, slots=True)
class _Pair:
    """这个版本，和它的上一个已发布版本。"""

    version: PackageVersionTable
    base: PackageVersionTable


async def _find_pair(
    session: AsyncSession, account: CurrentAccount, label: VersionLabel
) -> _Pair | None:
    entry = await find_version(session, account, label)
    require_inspected(entry.version)
    base = await find_base_version(session, label)
    return _Pair(entry.version, base) if base is not None else None


def _change_kind(before: bytes | None, after: bytes | None) -> FileChangeKind:
    if before is None:
        return FileChangeKind.ADDED
    return FileChangeKind.REMOVED if after is None else FileChangeKind.MODIFIED


def changed_files(old_data: bytes, new_data: bytes) -> list[FileChangeOut]:
    """逐个比内容，不看 zip 里的校验和：crc32 能故意凑成一样，审核员就看不到改动了。"""
    old, new = read_package_files(old_data), read_package_files(new_data)
    listed = (*list_package_files(old_data), *list_package_files(new_data))
    is_text = {item.path: item.is_text for item in listed}
    changes = []
    for path in sorted(old.keys() | new.keys()):
        before, after = old.get(path), new.get(path)
        if before == after:
            continue
        change = FileChangeOut(
            path=path,
            change=_change_kind(before, after),
            is_text=is_text[path],
            before_size=len(before) if before is not None else None,
            after_size=len(after) if after is not None else None,
        )
        changes.append(change)
    return changes


def _changed_permissions(pair: _Pair) -> list[PermissionChangeOut]:
    old, new = pair.base.permissions, pair.version.permissions
    if old is None or new is None:
        # 权限摘要和清单一起写入，看得了文件就一定有
        return []
    changes = permission_changes(old, new)
    return [PermissionChangeOut.model_validate(change, from_attributes=True) for change in changes]


async def list_changes(
    session: AsyncSession, storage: PackageStorage, account: CurrentAccount, label: VersionLabel
) -> ChangesOut:
    pair = await _find_pair(session, account, label)
    if pair is None:
        return ChangesOut(base_version=None, permissions=[], files=[])
    old_data, new_data = await download_artifacts(session, storage, pair.base, pair.version)
    return ChangesOut(
        base_version=pair.base.version,
        permissions=_changed_permissions(pair),
        files=await unpack(changed_files, old_data, new_data),
    )


def _diff_file(old_data: bytes, new_data: bytes, path: str) -> list[DiffLine] | None:
    """只有一边有这个文件时，另一边当作空文件。太大、没有比较时返回空。"""
    listed = (*list_package_files(old_data), *list_package_files(new_data))
    found = [item for item in listed if item.path == path]
    if not found:
        raise file_not_found()
    if not found[0].is_text:
        raise bad_request("FILE_NOT_TEXT", "二进制文件不能逐行比较")
    if any(item.size > TEXT_MAX_BYTES for item in found):
        return None
    old = read_package_file(old_data, path) or b""
    new = read_package_file(new_data, path) or b""
    return diff_lines(old.decode("utf-8"), new.decode("utf-8"))


async def diff_file(
    session: AsyncSession,
    storage: PackageStorage,
    account: CurrentAccount,
    label: VersionLabel,
    *,
    path: str,
) -> FileDiffOut:
    pair = await _find_pair(session, account, label)
    if pair is None:
        raise not_found("NO_BASE_VERSION", "没有更早的已发布版本可以比较")
    old_data, new_data = await download_artifacts(session, storage, pair.base, pair.version)
    lines = await unpack(_diff_file, old_data, new_data, path)
    return FileDiffOut(
        path=path,
        base_version=pair.base.version,
        lines=lines or [],
        too_large=lines is None,
    )
