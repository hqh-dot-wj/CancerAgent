"""新上架的版本：制品、README、图标从私有桶到公开桶（docs/design/store-v1.md 5.4 第 2 步）。

制品缺了、坏了、读不出来的版本这次不上架，其余的照常发布：不能因为一个制品有问题，别的版本就吊销
不了。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass

from tuf.api.metadata import TargetFile

from app.packages.rules import PackageRejected, read_package_file
from app.storage import Bucket, ObjectMissingError
from app.tuf.layout import (
    ICON_TYPE,
    IMMUTABLE_CACHE,
    PACKAGE_TYPE,
    README_TYPE,
    package_paths,
    target_key,
)
from app.tuf.releases import Release
from app.tuf.state import SigningContext
from app.tuf.transfers import run_each, try_each

logger = logging.getLogger(__name__)

HASH_ALGORITHM = "sha256"
README_FILE = "README.md"
ICON_FILE = "icon.png"
# 制品整个读进内存，一个最大 8 MiB
STAGE_CONCURRENCY = 4


class ArtifactProblem(Exception):
    """私有桶里的制品不能上架，说明给仓库管理员看。"""


@dataclass(frozen=True, slots=True)
class PublicFile:
    """公开桶里的一个目标文件。"""

    path: str
    data: bytes
    content_type: str

    def target(self) -> TargetFile:
        return TargetFile.from_data(self.path, self.data, [HASH_ALGORITHM])


@dataclass(frozen=True, slots=True)
class Staged:
    """extras 是 README、图标的条目；problem 不为空时没有上架。"""

    release: Release
    extras: tuple[TargetFile, ...] = ()
    problem: str | None = None


async def upload_target(ctx: SigningContext, file: PublicFile) -> None:
    digest = file.target().hashes[HASH_ALGORITHM]
    await ctx.storage.put(
        Bucket.PUBLIC,
        target_key(file.path, digest),
        file.data,
        content_type=file.content_type,
        cache_control=IMMUTABLE_CACHE,
    )


def _open_artifact(release: Release, data: bytes) -> list[PublicFile]:
    """制品和里面的 README、图标。没有的不列。"""
    if hashlib.sha256(data).hexdigest() != release.sha256:
        raise ArtifactProblem("私有桶里的制品和上传时的 sha256 对不上")
    paths = package_paths(release.package_id, release.version)
    try:
        readme = read_package_file(data, README_FILE)
        icon = read_package_file(data, ICON_FILE)
    except PackageRejected as exc:
        raise ArtifactProblem("制品读不出来") from exc
    files = [PublicFile(paths.artifact, data, PACKAGE_TYPE)]
    if readme is not None:
        files.append(PublicFile(paths.readme, readme, README_TYPE))
    if icon is not None:
        files.append(PublicFile(paths.icon, icon, ICON_TYPE))
    return files


async def _read_artifact(ctx: SigningContext, release: Release) -> list[PublicFile]:
    """读的时候不管出什么错，都只算这个版本的问题。底层的说明可能带地址、请求号，只进日志。"""
    try:
        data = await ctx.storage.get(Bucket.PRIVATE, release.object_key)
        return await asyncio.to_thread(_open_artifact, release, data)
    except ArtifactProblem:
        raise
    except ObjectMissingError as exc:
        raise ArtifactProblem("私有桶里没有这个制品") from exc
    except Exception as exc:
        logger.warning("%s 的制品没有读成", release.label, exc_info=True)
        raise ArtifactProblem(f"制品没有读成（{type(exc).__name__}）") from exc


async def _stage_one(ctx: SigningContext, release: Release) -> Staged:
    try:
        files = await _read_artifact(ctx, release)
    except ArtifactProblem as exc:
        return Staged(release, problem=str(exc))
    await run_each(files, lambda file: upload_target(ctx, file))
    return Staged(release, extras=tuple(file.target() for file in files[1:]))


async def stage_releases(ctx: SigningContext, releases: Sequence[Release]) -> list[Staged]:
    """公开桶写不进去这类错误照样抛出，任务整个重来。"""
    results = await try_each(
        releases, lambda release: _stage_one(ctx, release), concurrency=STAGE_CONCURRENCY
    )
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return [result for result in results if isinstance(result, Staged)]
