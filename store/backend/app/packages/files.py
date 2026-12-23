"""看制品里的文件（docs/design/store-v1.md 4.7）。

内容是不受信的，只当作字符串返回，不渲染也不执行。结构检查通过以后才能看；解压放在工作线程里，不堵
事件循环。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts.deps import CurrentAccount
from app.enums import VersionStatus
from app.errors import StoreError, conflict, not_found
from app.packages.access import VersionLabel, find_version
from app.packages.rules import list_package_files, read_package_file
from app.packages.rules.limits import FILE_MAX_BYTES
from app.packages.schemas import FileContentOut, FileOut
from app.packages.tables import PackageVersionTable
from app.storage import Bucket, PackageStorage

TEXT_MAX_BYTES = 1024 * 1024
_UNPACKING = anyio.CapacityLimiter(4)


def file_not_found() -> StoreError:
    return not_found("FILE_NOT_FOUND", "包里没有这个文件")


def require_inspected(version: PackageVersionTable) -> None:
    """重新检查的时候也看不了：检查的结果会整体替换。"""
    if version.status == VersionStatus.CHECKING.value or version.manifest is None:
        raise conflict("PACKAGE_NOT_INSPECTED", "结构检查还没通过，看不了里面的文件")


async def unpack[**P, T](work: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """在线程里解包。一个包解开最多 32 MiB，看改动要同时解两个，所以限制同时解几份。"""
    return await anyio.to_thread.run_sync(partial(work, *args, **kwargs), limiter=_UNPACKING)


async def download_artifacts(
    session: AsyncSession, storage: PackageStorage, *versions: PackageVersionTable
) -> list[bytes]:
    """下载可能很慢，先把数据库连接还掉，别的请求还要用。之后不能再用 session 查库。"""
    await session.commit()
    downloads = (storage.get(Bucket.PRIVATE, version.object_key) for version in versions)
    return await asyncio.gather(*downloads)


async def _open_version(
    session: AsyncSession, storage: PackageStorage, account: CurrentAccount, label: VersionLabel
) -> bytes:
    entry = await find_version(session, account, label)
    require_inspected(entry.version)
    (data,) = await download_artifacts(session, storage, entry.version)
    return data


async def list_files(
    session: AsyncSession, storage: PackageStorage, account: CurrentAccount, label: VersionLabel
) -> list[FileOut]:
    data = await _open_version(session, storage, account, label)
    files = await unpack(list_package_files, data)
    return [FileOut(path=item.path, size=item.size, is_text=item.is_text) for item in files]


def _read_file(data: bytes, path: str, *, full: bool) -> FileContentOut | None:
    file = next((item for item in list_package_files(data) if item.path == path), None)
    if file is None:
        return None
    text = None
    limit = FILE_MAX_BYTES if full else TEXT_MAX_BYTES
    if file.is_text:
        content = read_package_file(data, path) or b""
        # 检查时确认过是 UTF-8，解不开的只会是截断处的半个字符
        text = content[:limit].decode("utf-8", errors="ignore")
    return FileContentOut(
        path=path,
        size=file.size,
        is_text=file.is_text,
        text=text,
        truncated=file.is_text and file.size > limit,
    )


async def get_file(
    session: AsyncSession,
    storage: PackageStorage,
    account: CurrentAccount,
    label: VersionLabel,
    *,
    path: str,
    full: bool,
) -> FileContentOut:
    """full 为假时，太大的文本只给开头一段。"""
    data = await _open_version(session, storage, account, label)
    content = await unpack(_read_file, data, path, full=full)
    if content is None:
        raise file_not_found()
    return content
