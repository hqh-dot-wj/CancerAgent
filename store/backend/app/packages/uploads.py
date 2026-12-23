"""上传一个版本（docs/design/store-v1.md 4.5 第 1 步）：检查、存制品、建版本、投递检查任务。

- 这里只读清单里标识包的几个字段，完整的检查由任务做。
- 存制品可能很慢，那时不占着数据库连接，也不锁着别人：在请求的事务里检查完就提交，存好以后另开一个
  事务，锁住包再检查一遍才写库。
- 同一个包的上传排着队写：锁住包的行；第一次上传还没有这一行，锁发布者的行。版本号的唯一另有数据库
  约束兜底，冲突了也是 409。
- 先有制品才有版本，所以查得到的版本一定有制品；版本没写成，就把刚存的删掉。
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from http import HTTPStatus

import anyio
import psycopg
from fastapi import UploadFile
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import AuditEvent, StoreAuditEventTable, record
from app.config import StoreSettings
from app.enums import ActiveStatus, AuditOutcome, PackageType, VersionStatus
from app.errors import StoreError, conflict, forbidden, too_many_requests
from app.ids import new_id, utcnow
from app.jobs.queue import enqueue_check
from app.packages.access import VersionLabel
from app.packages.rules import PackageIdentity, PackageRejected, read_identity
from app.packages.schemas import UploadOut
from app.packages.tables import VERSION_ID_PREFIX, PackageTable, PackageVersionTable
from app.packages.upload_body import UPLOAD_ACTION, read_upload
from app.packages.views import version_brief
from app.packages.writes import WriteContext
from app.publishers.access import find_namespace_owner, require_active_publisher
from app.publishers.tables import PublisherTable
from app.schemas import PackageRef, PublisherRef
from app.storage import Bucket, PackageStorage, upload_key

logger = logging.getLogger(__name__)
_RATE_WINDOW = timedelta(hours=1)
_UNFINISHED = (
    VersionStatus.CHECKING.value,
    VersionStatus.IN_REVIEW.value,
    VersionStatus.SIGNING.value,
)


def _version_exists() -> StoreError:
    return conflict("VERSION_EXISTS", "这个版本号已经上传过")


def _owned_by_other() -> StoreError:
    return conflict("PACKAGE_OWNED_BY_OTHER", "这个包属于别的发布者")


def _package_invalid(rejected: PackageRejected) -> StoreError:
    issues = [
        {"code": issue.code.value, "path": issue.path, "message": issue.message}
        for issue in rejected.issues
    ]
    return StoreError(
        status_code=HTTPStatus.BAD_REQUEST,
        code="PACKAGE_INVALID",
        title="包不合规",
        extensions={"issues": issues},
    )


async def _check_rate(session: AsyncSession, publisher_id: str, per_hour: int) -> None:
    """只数成功的上传。"""
    event = StoreAuditEventTable
    stmt = select(func.count()).where(
        event.action == UPLOAD_ACTION,
        event.outcome == AuditOutcome.SUCCESS.value,
        event.at > utcnow() - _RATE_WINDOW,
        event.summary["publisher_id"].as_string() == publisher_id,
    )
    if (await session.scalar(stmt) or 0) >= per_hour:
        raise too_many_requests("UPLOAD_RATE_LIMITED", f"每小时最多上传 {per_hour} 次")


@dataclass(frozen=True, slots=True)
class _Upload:
    """读过清单的上传。版本的 ID 先定下来：制品的键里有它。"""

    version_id: str
    publisher_id: str
    identity: PackageIdentity
    sha256: str
    data: bytes = field(repr=False)

    @property
    def label(self) -> VersionLabel:
        return VersionLabel(self.identity.package_id, self.identity.version)

    @property
    def object_key(self) -> str:
        return upload_key(self.version_id)


def _read(data: bytes, publisher_id: str) -> _Upload:
    try:
        identity = read_identity(data)
    except PackageRejected as exc:
        raise _package_invalid(exc) from exc
    return _Upload(
        version_id=new_id(VERSION_ID_PREFIX),
        publisher_id=publisher_id,
        identity=identity,
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
    )


async def _lock_package(
    session: AsyncSession, package_id: str, publisher_id: str
) -> PackageTable | None:
    """锁住包的行；没有这个包时锁住的是发布者的行，返回空。

    有包的时候也对发布者加共享锁：停用、吊销发布者要改这一行，这样两边总有先后，不会在吊销完了以后
    又多出一个版本。
    """
    known = await session.scalar(select(PackageTable.id).where(PackageTable.id == package_id))
    publisher = select(PublisherTable.status).where(PublisherTable.id == publisher_id)
    status = await session.scalar(publisher.with_for_update(read=known is not None))
    if status != ActiveStatus.ACTIVE.value:
        raise forbidden("PUBLISHER_DISABLED", "发布者已停用")
    package = select(PackageTable).where(PackageTable.id == package_id)
    return await session.scalar(package.with_for_update())


async def _check_slot(
    session: AsyncSession, identity: PackageIdentity, unfinished_max: int
) -> None:
    """版本号没被占用，没走完流程的版本没到上限。"""
    version = PackageVersionTable
    stmt = select(
        func.count().filter(version.version == identity.version),
        func.count().filter(version.status.in_(_UNFINISHED)),
    ).where(
        version.package_id == identity.package_id,
        version.status != VersionStatus.REJECTED.value,
    )
    taken, unfinished = (await session.execute(stmt)).one()
    if taken:
        raise _version_exists()
    if unfinished >= unfinished_max:
        raise conflict(
            "VERSIONS_IN_PROGRESS", f"一个包最多同时有 {unfinished_max} 个没走完流程的版本"
        )


async def _flush(session: AsyncSession) -> None:
    """写进数据库；锁没拦住的重复，由唯一约束拦下来。"""
    try:
        await session.flush()
    except IntegrityError as exc:
        cause = exc.orig
        constraint = cause.diag.constraint_name if isinstance(cause, psycopg.Error) else None
        if constraint == "uq_package_version_live":
            raise _version_exists() from exc
        if constraint == "pk_package":
            raise _owned_by_other() from exc
        raise


async def _admit(
    session: AsyncSession, upload: _Upload, unfinished_max: int
) -> PackageTable | None:
    """按顺序检查归属、类型、版本号和数量，返回锁住的包；第一次上传时还没有包，返回空。"""
    identity, publisher_id = upload.identity, upload.publisher_id
    if await find_namespace_owner(session, identity.namespace, lock=True) != publisher_id:
        raise forbidden("NAMESPACE_NOT_VERIFIED", "命名空间没有认证给你的发布者")
    package = await _lock_package(session, identity.package_id, publisher_id)
    if package is None:
        return None
    if package.publisher_id != publisher_id:
        raise _owned_by_other()
    if package.type != identity.type:
        raise conflict("PACKAGE_TYPE_MISMATCH", "包的类型定下来以后不能变")
    await _check_slot(session, identity, unfinished_max)
    return package


async def _write(
    session: AsyncSession, upload: _Upload, unfinished_max: int, *, uploaded_by: str
) -> PackageVersionTable:
    """再检查一遍，建版本，投递检查任务。包的显示名和摘要跟着这次的走；第一次上传时新建包。"""
    identity = upload.identity
    package = await _admit(session, upload, unfinished_max)
    if package is None:
        package = PackageTable(
            id=identity.package_id, publisher_id=upload.publisher_id, type=identity.type
        )
        session.add(package)
    package.display_name = identity.display_name
    package.summary = identity.summary
    package.updated_at = utcnow()
    await _flush(session)
    version = PackageVersionTable(
        id=upload.version_id,
        package_id=identity.package_id,
        version=identity.version,
        sha256=upload.sha256,
        size=len(upload.data),
        object_key=upload.object_key,
        uploaded_by=uploaded_by,
    )
    session.add(version)
    await _flush(session)
    await enqueue_check(session, version.id)
    return version


async def _store_and_write(
    ctx: WriteContext, upload: _Upload, *, storage: PackageStorage, unfinished_max: int
) -> PackageVersionTable:
    target = ("version", str(upload.label))
    summary = {
        "publisher_id": upload.publisher_id,
        "version_id": upload.version_id,
        "size": len(upload.data),
    }
    try:
        await storage.put(Bucket.PRIVATE, upload.object_key, upload.data)
        async with ctx.factory() as session, session.begin():
            version = await _write(session, upload, unfinished_max, uploaded_by=ctx.account.id)
            record(session, AuditEvent(UPLOAD_ACTION, ctx.account.actor(), target, summary))
    except BaseException:
        await _discard(ctx.factory, storage, upload)
        raise
    return version


async def _discard(
    factory: async_sessionmaker[AsyncSession], storage: PackageStorage, upload: _Upload
) -> None:
    """版本没写成，删掉刚存的制品。

    提交时断了线，其实可能已经写成了：查过确实没有才删，查不了就留着，多一个文件没有害处。
    """
    try:
        async with factory() as session:
            is_written = await session.get(PackageVersionTable, upload.version_id) is not None
        if not is_written:
            await storage.delete(Bucket.PRIVATE, upload.object_key)
    except Exception:
        logger.exception("没能删掉上传失败留下的制品 %s", upload.object_key)


async def upload_package(
    ctx: WriteContext, file: UploadFile, *, storage: PackageStorage, settings: StoreSettings
) -> UploadOut:
    unfinished_max = settings.versions_in_progress_max
    async with ctx.auditing_refusals(UPLOAD_ACTION, ("version", None)) as draft:
        membership = require_active_publisher(ctx.account)
        publisher_id = membership.publisher_id
        draft.summary["publisher_id"] = publisher_id
        await _check_rate(ctx.session, publisher_id, settings.upload_per_hour)
        data = await read_upload(file)
        upload = await anyio.to_thread.run_sync(_read, data, publisher_id)
        draft.target = ("version", str(upload.label))
        await _admit(ctx.session, upload, unfinished_max)
        # 放开锁，还掉连接
        await ctx.session.commit()
        version = await _store_and_write(
            ctx, upload, storage=storage, unfinished_max=unfinished_max
        )
    identity = upload.identity
    publisher = PublisherRef(
        name=membership.publisher_name, display_name=membership.publisher_display_name
    )
    return UploadOut(
        package=PackageRef(
            id=identity.package_id,
            type=PackageType(identity.type),
            display_name=identity.display_name,
            publisher=publisher,
        ),
        version=version_brief(version, {ctx.account.id: ctx.account.display_name}),
    )
