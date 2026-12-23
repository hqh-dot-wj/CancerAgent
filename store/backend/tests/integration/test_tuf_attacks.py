"""下载域名被人控制、在线密钥被盗时，客户端拒绝的情况（docs/design/store-v1.md 5.1、14.1）。

客户端是 tuf.ngclient。坏的元数据都在测试里从自己签的改出来：换一个字节、换成旧的、用别的密钥签。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import timedelta
from pathlib import Path

import pytest
from securesystemslib.signer import CryptoSigner, Signer
from tuf.api.exceptions import (
    BadVersionNumberError,
    DownloadHTTPError,
    DownloadLengthMismatchError,
    ExpiredMetadataError,
    LengthOrHashMismatchError,
    RepositoryError,
    UnsignedMetadataError,
)
from tuf.api.metadata import Metadata, MetaFile, Root, Snapshot, Targets, Timestamp
from tuf.ngclient import FetcherInterface, Updater

from app.enums import TufRole, VersionStatus
from app.ids import utcnow
from app.jobs.context import JobContext
from app.storage import Bucket
from app.tuf.ceremony import next_root
from tests.support.packages import FUNCTION_ID, function_package
from tests.support.signing import (
    CATALOG,
    REVOCATIONS,
    Client,
    OfflineKeys,
    PublicServer,
    Repository,
    open_repository,
    serve_public,
)
from tests.support.storage import MemoryStorage

pytestmark = [pytest.mark.integration, pytest.mark.security]

TIMESTAMP_KEY = "metadata/timestamp.json"
ARTIFACT = f"packages/{FUNCTION_ID}/1.0.0/echo-tool-1.0.0.agentpkg"
README = f"packages/{FUNCTION_ID}/1.0.0/README.md"
TOMORROW = timedelta(days=1)
FLIPS_PER_FILE = 100


@pytest.fixture
def server(storage: MemoryStorage) -> Iterator[PublicServer]:
    with serve_public(storage) as running:
        yield running


class MemoryFetcher(FetcherInterface):
    """直接读内存里的公开桶：改字节的测试要同步几百次，走 HTTP 太慢。"""

    def __init__(self, storage: MemoryStorage) -> None:
        self._storage = storage
        self.overrides: dict[str, bytes] = {}

    def _fetch(self, url: str) -> Iterator[bytes]:
        key = url.removeprefix("https://download.test/")
        data = self.overrides.get(key, self._storage.objects.get((Bucket.PUBLIC, key)))
        if data is None:
            raise DownloadHTTPError("没有这个文件", 404)
        return iter([data])

    def updater(self, root: Metadata[Root], directory: Path) -> Updater:
        (directory / "targets").mkdir(parents=True, exist_ok=True)
        return Updater(
            metadata_dir=str(directory / "metadata"),
            metadata_base_url="https://download.test/metadata/",
            target_dir=str(directory / "targets"),
            target_base_url="https://download.test/targets/",
            fetcher=self,
            bootstrap=root.to_bytes(),
        )


def _flipped(data: bytes) -> Iterator[tuple[int, bytes]]:
    """(位置, 翻转了那个字节最低位的内容)。从头到尾均匀取 FLIPS_PER_FILE 处，短的文件每个字节都取。

    不翻转别的位：0x20 会把签名里的十六进制换成大写，内容没有变。
    """
    for index in range(0, len(data), max(1, len(data) // FLIPS_PER_FILE)):
        yield index, data[:index] + bytes([data[index] ^ 1]) + data[index + 1 :]


@pytest.mark.parametrize(
    "key",
    [
        "metadata/2.root.json",
        TIMESTAMP_KEY,
        "metadata/2.snapshot.json",
        "metadata/2.targets.json",
    ],
)
async def test_changed_metadata_bytes_are_rejected(
    job_context: JobContext, storage: MemoryStorage, tmp_path: Path, key: str
) -> None:
    repository = await open_repository(job_context)
    first = repository.current_root
    await repository.renew_root()
    await repository.approve(function_package())
    await repository.publish()
    fetcher = MemoryFetcher(storage)
    fetcher.updater(first, tmp_path / "control").refresh()

    accepted = []
    for position, changed in _flipped(storage.objects[Bucket.PUBLIC, key]):
        fetcher.overrides[key] = changed
        try:
            fetcher.updater(first, tmp_path / "client").refresh()
        except RepositoryError:
            continue
        accepted.append(position)
    assert accepted == []


@pytest.mark.parametrize("path", [CATALOG, REVOCATIONS, ARTIFACT, README])
async def test_changed_target_bytes_are_rejected(
    job_context: JobContext, storage: MemoryStorage, tmp_path: Path, path: str
) -> None:
    repository = await open_repository(job_context)
    await repository.approve(function_package())
    await repository.publish()
    fetcher = MemoryFetcher(storage)
    updater = fetcher.updater(repository.current_root, tmp_path)
    info = updater.get_targetinfo(path)
    assert info is not None
    directory, _, name = path.rpartition("/")
    key = f"targets/{directory}/{info.hashes['sha256']}.{name}"

    accepted = []
    for position, changed in _flipped(storage.objects[Bucket.PUBLIC, key]):
        fetcher.overrides[key] = changed
        try:
            updater.download_target(info)
        except LengthOrHashMismatchError:
            continue
        accepted.append(position)
    assert accepted == []


async def test_changed_files_over_http(
    job_context: JobContext, storage: MemoryStorage, server: PublicServer, tmp_path: Path
) -> None:
    """走 HTTP 也一样：元数据改了同步不了，制品改了下载不了，改回来就好了。"""
    repository = await open_repository(job_context)
    data = function_package()
    await repository.approve(data)
    await repository.publish()
    client = Client(server, repository.current_root, tmp_path)
    timestamp = storage.objects[Bucket.PUBLIC, TIMESTAMP_KEY]
    server.overrides[TIMESTAMP_KEY] = timestamp.replace(b'"version":2', b'"version":3')
    with pytest.raises(UnsignedMetadataError):
        client.sync()
    server.overrides.clear()
    client.sync()

    artifacts = [
        key for key in repository.public_keys("targets/packages/") if key.endswith(".agentpkg")
    ]
    server.overrides.update({key: data[:-1] + b"x" for key in artifacts})
    with pytest.raises(LengthOrHashMismatchError):
        client.download(ARTIFACT)
    server.overrides.clear()
    assert client.download(ARTIFACT) == data


async def test_old_timestamp_is_rejected(
    job_context: JobContext, storage: MemoryStorage, server: PublicServer, tmp_path: Path
) -> None:
    """吊销以后把 timestamp.json 换回旧的：见过新的客户端不接受，不会装回被吊销的版本。"""
    repository = await open_repository(job_context)
    version_id = await repository.approve(function_package())
    await repository.publish()
    old = storage.objects[Bucket.PUBLIC, TIMESTAMP_KEY]
    await repository.request(version_id, VersionStatus.REVOKED)
    await repository.publish()
    client = Client(server, repository.current_root, tmp_path).sync()
    server.overrides[TIMESTAMP_KEY] = old
    with pytest.raises(BadVersionNumberError):
        client.sync()


async def test_old_snapshot_is_rejected(
    job_context: JobContext, storage: MemoryStorage, server: PublicServer, tmp_path: Path
) -> None:
    """timestamp 记着 snapshot 的长度和哈希：新的文件名底下放旧的内容，新来的客户端也不接受。

    ECDSA 签名的长度每次会差一两个字节：旧的比新的长，会因为太长被拒；不然就是长度或哈希不符。
    """
    repository = await open_repository(job_context)
    await repository.approve(function_package())
    await repository.publish()
    server.overrides["metadata/2.snapshot.json"] = storage.objects[
        Bucket.PUBLIC, "metadata/1.snapshot.json"
    ]
    with pytest.raises((LengthOrHashMismatchError, DownloadLengthMismatchError)):
        Client(server, repository.current_root, tmp_path).sync()


async def test_expired_timestamp_is_rejected(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    """有人拦着不让客户端看到更新：timestamp 24 小时一过，客户端就知道不对了。"""
    repository = await open_repository(job_context, published=False)
    repository.at(utcnow() - TOMORROW - timedelta(minutes=1))
    await repository.publish()
    client = Client(server, repository.current_root, tmp_path)
    with pytest.raises(ExpiredMetadataError):
        client.sync()
    repository.at(utcnow())
    await repository.resign()
    client.sync()


def _reissue(
    repository: Repository, signers: Mapping[TufRole, Signer], targets: MetaFile | None = None
) -> dict[str, bytes]:
    """照着上线的一套重做一遍，版本号都加 1，各角色用给的密钥签。返回要换上去的文件。

    targets 不为空时，snapshot 指着它，不出新的 targets。
    """
    objects = repository.storage.objects
    timestamp = Metadata[Timestamp].from_bytes(objects[Bucket.PUBLIC, TIMESTAMP_KEY])
    snapshot_version = timestamp.signed.snapshot_meta.version
    snapshot = Metadata[Snapshot].from_bytes(
        objects[Bucket.PUBLIC, f"metadata/{snapshot_version}.snapshot.json"]
    )
    files: dict[str, bytes] = {}
    if targets is None:
        current = snapshot.signed.meta["targets.json"].version
        body = Metadata[Targets].from_bytes(
            objects[Bucket.PUBLIC, f"metadata/{current}.targets.json"]
        )
        body.signed.version += 1
        body.sign(signers[TufRole.TARGETS])
        files[f"metadata/{body.signed.version}.targets.json"] = body.to_bytes()
        targets = MetaFile(body.signed.version)
    snapshot.signed.version += 1
    snapshot.signed.meta["targets.json"] = targets
    snapshot.sign(signers[TufRole.SNAPSHOT])
    files[f"metadata/{snapshot.signed.version}.snapshot.json"] = snapshot.to_bytes()
    timestamp.signed.version += 1
    timestamp.signed.snapshot_meta = MetaFile(snapshot.signed.version)
    timestamp.sign(signers[TufRole.TIMESTAMP])
    files[TIMESTAMP_KEY] = timestamp.to_bytes()
    return files


@pytest.mark.parametrize("role", [TufRole.TARGETS, TufRole.SNAPSHOT, TufRole.TIMESTAMP])
async def test_a_key_outside_root_is_rejected(
    job_context: JobContext, server: PublicServer, tmp_path: Path, role: TufRole
) -> None:
    """三个角色缺哪一把真的密钥都不行：另外两把都拿到了，也签不出客户端认的一套。"""
    repository = await open_repository(job_context)
    await repository.approve(function_package())
    await repository.publish()
    client = Client(server, repository.current_root, tmp_path).sync()

    real = dict(repository.signers.keys)
    server.overrides.update(_reissue(repository, real | {role: CryptoSigner.generate_ecdsa()}))
    with pytest.raises(UnsignedMetadataError):
        client.sync()
    server.overrides.clear()
    server.overrides.update(_reissue(repository, real))
    client.sync()  # 对照：三把都是真的，客户端就接受


async def test_stolen_timestamp_and_snapshot_keys_cannot_roll_back(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    """拿到 timestamp、snapshot 两把密钥，也不能让见过新版的客户端退回旧的 targets。"""
    repository = await open_repository(job_context)
    version_id = await repository.approve(function_package())
    await repository.publish()
    await repository.request(version_id, VersionStatus.REVOKED)
    await repository.publish()
    client = Client(server, repository.current_root, tmp_path).sync()
    server.overrides.update(_reissue(repository, repository.signers.keys, targets=MetaFile(2)))
    with pytest.raises(BadVersionNumberError):
        client.sync()


@pytest.mark.parametrize("theft", ["online", "one-offline"])
async def test_root_cannot_be_replaced_without_two_offline_keys(
    job_context: JobContext, server: PublicServer, tmp_path: Path, theft: str
) -> None:
    """下载域名和在线密钥全丢了，或者丢了一把离线密钥，都换不掉客户端信任的 root。"""
    repository = await open_repository(job_context)
    client = Client(server, repository.current_root, tmp_path).sync()
    attacker = OfflineKeys()
    forged = next_root(
        repository.current_root.signed, attacker.public(), {}, expires=utcnow() + TOMORROW
    )
    attacker.sign(forged)
    if theft == "online":
        for signer in repository.signers.keys.values():
            forged.sign(signer, append=True)
    else:
        repository.offline.sign(forged, count=1)
    server.overrides["metadata/2.root.json"] = forged.to_bytes()
    with pytest.raises(UnsignedMetadataError):
        client.sync()

    repository.offline.sign(forged, count=2)
    server.overrides["metadata/2.root.json"] = forged.to_bytes()
    client.sync()  # 对照：两把离线密钥都签了，客户端就接受
