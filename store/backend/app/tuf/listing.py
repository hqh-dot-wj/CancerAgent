"""上线着的 targets 里有什么：制品的条目，目录和吊销清单的内容（docs/design/store-v1.md 5.3）。

listed 是 targets 元数据里的全部条目：目标路径 → 长度、哈希、自定义字段。
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping

from tuf.api.metadata import TargetFile

from app.storage import Bucket, ObjectMissingError
from app.tuf.layout import package_paths, target_key
from app.tuf.releases import Release
from app.tuf.staging import HASH_ALGORITHM
from app.tuf.state import SigningContext

logger = logging.getLogger(__name__)


def find_artifact(listed: Mapping[str, TargetFile], release: Release) -> TargetFile | None:
    """这个版本的制品的条目；没有，或者内容不是它的，为空。"""
    entry = listed.get(package_paths(release.package_id, release.version).artifact)
    if entry is None or entry.hashes.get(HASH_ALGORITHM) != release.sha256:
        return None
    return entry


async def read_document(
    ctx: SigningContext, listed: Mapping[str, TargetFile], path: str
) -> bytes | None:
    """目录或吊销清单在公开桶里的内容。还没有，或者被删、被改了时为空。"""
    if path not in listed:
        return None
    digest = listed[path].hashes[HASH_ALGORITHM]
    try:
        data = await ctx.storage.get(Bucket.PUBLIC, target_key(path, digest))
    except ObjectMissingError:
        data = b""
    if hashlib.sha256(data).hexdigest() == digest:
        return data
    logger.warning("公开桶里的 %s 缺失或和元数据不符", path)
    return None
