"""把数据库里的变动发布成新的元数据（docs/design/store-v1.md 5.3、5.4）。

1. 上一次发布已经公开、没来得及记成上线的，先补上（recovery.py）；
2. 按数据库的全部状态算出 targets、目录、吊销清单应该是什么样；和现在上线的一样时不出新版本；
3. 先传目标文件，再传 targets、snapshot，最后传 timestamp.json；
4. 全部上线以后，在一个事务里改版本的状态、记审计；
5. 清掉吊销的文件和过了保留期的旧文件，清不掉的下次再清。

中途失败就整个重来，版本号接着往上加。已经传上去的文件没有被 timestamp 指着，客户端看不到。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from tuf.api.metadata import TargetFile

from app.tuf.cleanup import sweep_expired, sweep_revoked
from app.tuf.documents import render_catalog, render_revocations
from app.tuf.errors import ReleaseIncompleteError
from app.tuf.issuing import Issued, Issuer, store_and_upload, upload_timestamp
from app.tuf.layout import CATALOG_PATH, JSON_TYPE, REVOCATIONS_PATH, package_paths
from app.tuf.listing import find_artifact, read_document
from app.tuf.recovery import catch_up
from app.tuf.releases import Release, load_releases
from app.tuf.settling import settle
from app.tuf.staging import HASH_ALGORITHM, PublicFile, Staged, stage_releases, upload_target
from app.tuf.state import MetadataLock, SigningContext, load_state
from app.tuf.transfers import run_each


@dataclass(frozen=True, slots=True)
class Content:
    """这一版该有的内容。releases 不含有问题的，它们写在 problems 里。"""

    files: dict[str, TargetFile]
    releases: list[Release]
    problems: list[str]


def _artifact_target(release: Release) -> TargetFile:
    return TargetFile(
        length=release.size,
        hashes={HASH_ALGORITHM: release.sha256},
        path=package_paths(release.package_id, release.version).artifact,
        unrecognized_fields={
            "custom": {
                "status": release.target.value,
                "type": release.package_type,
                "risk": release.risk,
                "permissionsSha256": release.permissions_sha256,
            }
        },
    )


def _listed_extras(listed: Mapping[str, TargetFile], release: Release) -> tuple[TargetFile, ...]:
    """上过架的版本，README 和图标沿用现在的条目，不用再读制品。"""
    paths = package_paths(release.package_id, release.version)
    return tuple(listed[path] for path in (paths.readme, paths.icon) if path in listed)


async def _staged_releases(
    ctx: SigningContext, listed: Mapping[str, TargetFile], online: Sequence[Release]
) -> list[Staged]:
    known = [
        Staged(release, extras=_listed_extras(listed, release))
        for release in online
        if find_artifact(listed, release) is not None
    ]
    fresh = [release for release in online if find_artifact(listed, release) is None]
    return known + await stage_releases(ctx, fresh)


async def _document_files(
    ctx: SigningContext,
    listed: Mapping[str, TargetFile],
    content: Content,
    now: datetime,
) -> list[TargetFile]:
    """目录和吊销清单。内容变了，或者公开桶里那份读不出来了，才重新上传。"""
    catalog, revocations = await asyncio.gather(
        read_document(ctx, listed, CATALOG_PATH),
        read_document(ctx, listed, REVOCATIONS_PATH),
    )
    online = [item for item in content.releases if not item.is_revoked]
    revoked = [item for item in content.releases if item.is_revoked]
    rendered = [
        (CATALOG_PATH, render_catalog(online, content.files, now=now, previous=catalog), catalog),
        (REVOCATIONS_PATH, render_revocations(revoked, previous=revocations), revocations),
    ]
    documents = [PublicFile(path, data, JSON_TYPE) for path, data, _ in rendered]
    changed = [
        document
        for document, (_, data, previous) in zip(documents, rendered, strict=True)
        if data != previous
    ]
    await run_each(changed, lambda document: upload_target(ctx, document))
    return [document.target() for document in documents]


async def _assemble(
    ctx: SigningContext,
    listed: Mapping[str, TargetFile],
    releases: Sequence[Release],
    now: datetime,
) -> Content:
    """算出这一版的全部目标，新的文件随手传上去。"""
    staged = await _staged_releases(
        ctx, listed, [release for release in releases if not release.is_revoked]
    )
    good = [item for item in staged if item.problem is None]
    files = [_artifact_target(item.release) for item in good]
    files += [extra for item in good for extra in item.extras]
    content = Content(
        files={file.path: file for file in files},
        releases=[item.release for item in good] + [item for item in releases if item.is_revoked],
        problems=[f"{item.release.label}：{item.problem}" for item in staged if item.problem],
    )
    documents = await _document_files(ctx, listed, content, now)
    content.files.update({document.path: document for document in documents})
    return content


async def publish_changes(ctx: SigningContext, lock: MetadataLock) -> None:
    now = ctx.now()
    async with ctx.session_factory() as session:
        state = await load_state(session)
    state = await catch_up(ctx, lock, state)
    async with ctx.session_factory() as session:
        releases = await load_releases(session, now)
    listed = state.chain.targets.signed.targets if state.chain else {}
    content = await _assemble(ctx, listed, releases, now)
    issued: list[Issued] = []
    if content.files != listed:
        issuer = Issuer(ctx, state.root.signed, state.highest, now)
        issued = await asyncio.to_thread(issuer.from_targets, content.files)
        await store_and_upload(ctx, issued, now)
        await upload_timestamp(ctx, lock, issued)
    if issued or any(release.is_changed for release in content.releases):
        await settle(ctx, lock, issued, content.releases, at=now)
    await sweep_revoked(ctx)
    await sweep_expired(ctx, now)
    if content.problems:
        raise ReleaseIncompleteError("；".join(content.problems))
