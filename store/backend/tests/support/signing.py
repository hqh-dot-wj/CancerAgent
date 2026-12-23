"""签名索引的测试环境：现造的离线密钥、跑发布任务、把公开桶当成下载域名的本地服务器和 ngclient。"""

from __future__ import annotations

import itertools
import json
import os
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from securesystemslib.signer import CryptoSigner, Key
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tuf.api.metadata import Metadata, Root, Targets
from tuf.ngclient import Updater

from app.enums import PackageType, TufRole, VersionStatus
from app.ids import utcnow
from app.jobs.context import JobContext, JobRun
from app.packages.rules import inspect_package
from app.packages.tables import PackageTable, PackageVersionTable
from app.publishers.tables import PublisherTable
from app.storage import Bucket
from app.tuf.ceremony import new_root, next_root
from app.tuf.job import handle_publish_changes, handle_resign
from app.tuf.root_publishing import RootResult, publish_root
from app.tuf.state import SigningContext
from app.tuf.tables import TufMetadataTable
from tests.support.accounts import add_publisher
from tests.support.fakes import MemorySigners
from tests.support.storage import MemoryStorage
from tests.support.versions import add_package, add_version

CATALOG = "catalog/v1/index.json"
REVOCATIONS = "revocations/v1/index.json"
ROOT_LIFETIME = timedelta(days=365)
FIRST_RUN = JobRun(payload={}, attempt=1, is_last=False)


class OfflineKeys:
    """三把离线密钥。"""

    def __init__(self) -> None:
        self.signers = [CryptoSigner.generate_ecdsa() for _ in range(3)]

    def public(self) -> list[Key]:
        return [signer.public_key for signer in self.signers]

    def sign(self, draft: Metadata[Root], count: int = 2) -> Metadata[Root]:
        for signer in self.signers[:count]:
            draft.sign(signer, append=True)
        return draft


def first_root(offline: OfflineKeys, online: Mapping[TufRole, Key]) -> Metadata[Root]:
    """第一版 root，两把离线密钥签过。"""
    return offline.sign(new_root(offline.public(), online, expires=utcnow() + ROOT_LIFETIME))


@dataclass
class Repository:
    """一个仓库。测试直接改 ctx 的时钟、storage 的内容和 signers 的密钥。"""

    ctx: JobContext
    storage: MemoryStorage
    signers: MemorySigners
    offline: OfflineKeys = field(default_factory=OfflineKeys)
    root: Metadata[Root] | None = None

    @property
    def signing(self) -> SigningContext:
        return SigningContext.of(self.ctx)

    @property
    def current_root(self) -> Metadata[Root]:
        assert self.root is not None
        return self.root

    def at(self, moment: datetime) -> None:
        """后面的任务都当成在这个时刻跑。"""
        self.ctx = replace(self.ctx, clock=lambda: moment)

    async def publish_root(self, draft: Metadata[Root]) -> RootResult:
        result = await publish_root(self.signing, draft)
        self.root = draft
        return result

    async def renew_root(
        self, online: Mapping[TufRole, Key] | None = None, *, expires: datetime | None = None
    ) -> RootResult:
        """出下一版 root：给了 online 就是换在线密钥，没给就是续期。"""
        draft = next_root(
            self.current_root.signed, [], online or {}, expires=expires or utcnow() + ROOT_LIFETIME
        )
        return await self.publish_root(self.offline.sign(draft))

    def rotate_key(self, role: TufRole) -> dict[TufRole, Key]:
        """worker 换上新的签名器，返回要写进下一版 root 的公钥。"""
        self.signers.keys[role] = CryptoSigner.generate_ecdsa()
        return {role: self.signers.keys[role].public_key}

    async def publish(self, *, is_last: bool = False) -> None:
        await handle_publish_changes(self.ctx, replace(FIRST_RUN, is_last=is_last))

    async def resign(self) -> None:
        await handle_resign(self.ctx, FIRST_RUN)

    async def versions(self) -> dict[TufRole, int]:
        """各角色最新的上线版本。"""
        rows = await self.metadata_rows()
        published = [row for row in rows if row.published_at is not None]
        return {TufRole(row.role): row.version for row in published}

    async def metadata_rows(self) -> list[TufMetadataTable]:
        async with self.ctx.session_factory() as session:
            stmt = select(TufMetadataTable).order_by(
                TufMetadataTable.role, TufMetadataTable.version
            )
            return list(await session.scalars(stmt))

    async def targets(self) -> Targets:
        """最新上线的 targets。"""
        rows = [row for row in await self.metadata_rows() if row.published_at is not None]
        latest = [row for row in rows if row.role == TufRole.TARGETS.value][-1]
        return Metadata[Targets].from_bytes(latest.body).signed

    async def version(self, version_id: str) -> PackageVersionTable:
        async with self.ctx.session_factory() as session:
            row = await session.get(PackageVersionTable, version_id)
        assert row is not None
        return row

    async def request(self, version_id: str, target: VersionStatus, **columns: Any) -> None:
        """写上等着发布的变动，和撤回、恢复、吊销的接口写的一样。"""
        values = {"pending_status": target.value} | columns
        if target is VersionStatus.REVOKED:
            values = {"revoked_by": "acc_test", "revoked_reason": "malicious"} | values
        async with self.ctx.session_factory() as session, session.begin():
            row = await session.get(PackageVersionTable, version_id)
            assert row is not None
            for name, value in values.items():
                setattr(row, name, value)

    async def approve(self, data: bytes, *, publisher: str = "example") -> str:
        """审核通过了一个包：制品在私有桶里，版本在签名中。返回版本的 ID。"""
        async with self.ctx.session_factory() as session, session.begin():
            row = await _add_approved(session, self.storage, data, publisher)
            return row.id

    def public_keys(self, prefix: str = "") -> list[str]:
        return sorted(
            key
            for bucket, key in self.storage.objects
            if bucket is Bucket.PUBLIC and key.startswith(prefix)
        )


async def _add_approved(
    session: AsyncSession, storage: MemoryStorage, data: bytes, publisher_name: str
) -> PackageVersionTable:
    inspected = inspect_package(data)
    identity, facts = inspected.identity, inspected.facts
    publisher = await session.scalar(
        select(PublisherTable).where(PublisherTable.name == publisher_name)
    )
    if publisher is None:
        publisher = await add_publisher(session, publisher_name, namespaces=())
    package = await session.get(PackageTable, identity.package_id)
    if package is None:
        package = await add_package(
            session,
            publisher,
            identity.package_id,
            package_type=PackageType(identity.type),
            display_name=identity.display_name,
        )
    return await add_version(
        session,
        package,
        identity.version,
        VersionStatus.SIGNING,
        artifact=(storage, data),
        manifest=facts.manifest,
        risk=facts.risk,
        permissions=facts.permissions,
        permissions_sha256=facts.permissions_sha256,
    )


async def open_repository(ctx: JobContext, *, published: bool = True) -> Repository:
    """做完 root 仪式的仓库；published 为真时第一套在线元数据也发布了。"""
    assert isinstance(ctx.storage, MemoryStorage)
    assert isinstance(ctx.signers, MemorySigners)
    repository = Repository(ctx=ctx, storage=ctx.storage, signers=ctx.signers)
    await repository.publish_root(first_root(repository.offline, repository.signers.public_keys()))
    if published:
        await repository.publish()
    return repository


@dataclass
class PublicServer:
    """overrides 里的路径返回换过的内容，用来模拟元数据、制品被人改了。"""

    base_url: str
    overrides: dict[str, bytes] = field(default_factory=dict)


@contextmanager
def serve_public(storage: MemoryStorage) -> Iterator[PublicServer]:
    """把公开桶当成下载域名，起在本机的随机端口上。"""
    overrides: dict[str, bytes] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            key = self.path.lstrip("/")
            data = overrides.get(key, storage.objects.get((Bucket.PUBLIC, key)))
            self.send_response(200 if data is not None else 404)
            self.send_header("Content-Length", str(len(data or b"")))
            self.end_headers()
            self.wfile.write(data or b"")

        def log_message(self, *_args: object) -> None:
            """不打印访问日志。"""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 系统里配了代理时，ngclient 会连本机也走代理
        with mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1"}):
            yield PublicServer(f"http://127.0.0.1:{server.server_port}", overrides)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class Client:
    """一个平台：信任的元数据存在自己的目录里，从 root 开始往前走。"""

    _numbers = itertools.count(1)

    def __init__(self, server: PublicServer, root: Metadata[Root], directory: Path) -> None:
        self._base_url = server.base_url
        self._root = root.to_bytes()
        self._directory = directory / f"client-{next(self._numbers)}"
        (self._directory / "targets").mkdir(parents=True)
        self._updater = self._new_updater()

    def _new_updater(self) -> Updater:
        return Updater(
            metadata_dir=str(self._directory / "metadata"),
            metadata_base_url=f"{self._base_url}/metadata/",
            target_dir=str(self._directory / "targets"),
            target_base_url=f"{self._base_url}/targets/",
            bootstrap=self._root,
        )

    def sync(self) -> Client:
        self._updater = self._new_updater()
        self._updater.refresh()
        return self

    def info(self, path: str) -> Any:
        return self._updater.get_targetinfo(path)

    def download(self, path: str) -> bytes:
        target = self._updater.get_targetinfo(path)
        assert target is not None, f"targets 里没有 {path}"
        return Path(self._updater.download_target(target)).read_bytes()

    def document(self, path: str) -> dict[str, Any]:
        document: dict[str, Any] = json.loads(self.download(path))
        return document

    def catalog(self) -> list[dict[str, Any]]:
        packages: list[dict[str, Any]] = self.document(CATALOG)["packages"]
        return packages

    def revocations(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = self.document(REVOCATIONS)["revocations"]
        return entries


def package_versions(packages: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, str]]:
    """目录 → 包 → 版本 → 状态。"""
    return {
        package["id"]: {item["version"]: item["status"] for item in package["versions"]}
        for package in packages
    }
