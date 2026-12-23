"""测试用的签名仓库（docs/design/store-v1.md 第 5 节、14.2）：现生成密钥和元数据，由本机的 HTTP
服务器提供。

    with serve_store() as store:
        store.repo.publish(function_package("1.0.0"))
        settings = store.settings(test_settings, tmp_path)     # 开发环境，直连本机
        await run_store_sync(sync_deps(settings, factory), force=True)

- publish、withdraw、revoke 改目录，随即出一版新的 targets、snapshot、timestamp，和仓库的发布任务
  一样；
- repo.files 是公开桶，路径 → 内容。测试直接改它：换回旧的一份、改一个字节、删掉；
- requests 是收到的请求路径，断言「没变就不下载」时用；overrides 给某个路径换上别的响应；
- 只监听 127.0.0.1 的随机端口，退出 with 时停掉。root 三把离线密钥、门限 2，在线角色各一把。
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from securesystemslib.signer import CryptoSigner
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tuf.api.metadata import (
    Metadata,
    MetaFile,
    Root,
    Signed,
    Snapshot,
    TargetFile,
    Targets,
    Timestamp,
)

from app.core.config import Settings
from app.core.locking import DistributedLockManager
from app.core.utils import utcnow
from app.toolhub.store_client.sync import StoreSyncDeps
from tests.conftest import FakeAsyncRedis
from tests.helpers.agentpkg import SamplePackage, catalog_package

CATALOG = "catalog/v1/index.json"
REVOCATIONS = "revocations/v1/index.json"
TIMESTAMP_FILE = "metadata/timestamp.json"
ONLINE_ROLES = ("targets", "snapshot", "timestamp")
LIFETIMES = {
    "root": timedelta(days=365),
    "targets": timedelta(days=30),
    "snapshot": timedelta(days=7),
    "timestamp": timedelta(days=1),
}
_ROOT_THRESHOLD = 2
_HOLD_SECONDS = 20.0
_POLL_SECONDS = 0.01  # 停服务器最多等这么久，默认的 0.5 秒会让每个测试都慢半秒

type Document = Mapping[str, Any] | bytes


def _iso(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _encoded(document: Document) -> bytes:
    """按 ASCII 写：测试要能放进落单的代理项，直接编成 UTF-8 会报错。"""
    return document if isinstance(document, bytes) else json.dumps(document).encode()


@dataclass
class _Listed:
    package: SamplePackage
    fields: dict[str, Any]  # 覆盖目录里的字段，如 status、publishedAt


class TufRepo:
    """一个签名仓库；构造时就有一份空的目录。"""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.offline = [CryptoSigner.generate_ecdsa() for _ in range(3)]
        self.online = {role: CryptoSigner.generate_ecdsa() for role in ONLINE_ROLES}
        self.revocations: list[dict[str, Any]] = []
        self._versions = dict.fromkeys(("root", *ONLINE_ROLES), 0)
        self._listed: dict[tuple[str, str], _Listed] = {}
        self.targets: dict[str, TargetFile] = {}
        self._snapshot: MetaFile | None = None
        self._root = Root(consistent_snapshot=True)
        for signer in self.offline:
            self._root.add_key(signer.public_key, "root")
        self._root.roles["root"].threshold = _ROOT_THRESHOLD
        for role, signer in self.online.items():
            self._root.add_key(signer.public_key, role)
        self._issue_root()
        self.release()

    # ------------------------------------------------------------ 目录

    @property
    def initial_root(self) -> bytes:
        """1.root.json：平台部署时带的那一份。"""
        return self.files["metadata/1.root.json"]

    def target_file(self, path: str) -> str:
        """目标路径在 files 里的位置：文件名前面带 sha256。"""
        directory, _, name = path.rpartition("/")
        return f"targets/{directory}/{self.targets[path].hashes['sha256']}.{name}"

    def catalog(self) -> dict[str, Any]:
        """现在的目录（5.3），每次返回新的一份：测试改了再交给 release。"""
        items = list(self._listed.values())
        packages = []
        for package_id in dict.fromkeys(item.package.id for item in items):
            listed = [item for item in items if item.package.id == package_id]
            entry = catalog_package(*(item.package for item in listed))
            entry["versions"] = [item.package.catalog_version(**item.fields) for item in listed]
            packages.append(entry)
        return {"schemaVersion": 1, "generatedAt": _iso(utcnow()), "packages": packages}

    def publish(self, *packages: SamplePackage, **fields: Any) -> None:
        """上架。fields 覆盖目录里这几个版本的字段，用目录里的驼峰名。"""
        for package in packages:
            self._listed[(package.id, package.version)] = _Listed(package, dict(fields))
            self._put_target(package.target_path, package.data)
            for name in ("README.md", "icon.png"):
                if name in package.files:
                    self._put_target(package.sibling_target(name), package.files[name])
        self.release()

    def withdraw(self, package: SamplePackage) -> None:
        self._listed[(package.id, package.version)].fields["status"] = "withdrawn"
        self.release()

    def revoke(
        self, *packages: SamplePackage, reason: str = "malicious", note: str = "测试里吊销的"
    ) -> None:
        """吊销：从目录和 targets 里去掉，删掉公开桶里的文件，写进吊销清单。"""
        for package in packages:
            self._listed.pop((package.id, package.version), None)
            for path in [item for item in self.targets if item.startswith(_folder(package))]:
                self.files.pop(self.target_file(path), None)
                del self.targets[path]
            self.revocations.append(
                {
                    "package": package.id,
                    "version": package.version,
                    "sha256": package.sha256,
                    "reason": reason,
                    "note": note,
                    "revokedAt": _iso(utcnow()),
                }
            )
        self.release()

    # ------------------------------------------------------------ 签名

    def release(
        self, *, catalog: Document | None = None, revocations: Document | None = None
    ) -> None:
        """出一版新的索引。两份文档不给时按现状生成；给了就原样放进去，内容不检查。"""
        listed = {"schemaVersion": 1, "revocations": self.revocations}
        self._put_target(CATALOG, _encoded(self.catalog() if catalog is None else catalog))
        self._put_target(REVOCATIONS, _encoded(listed if revocations is None else revocations))
        self.sign_targets()

    def sign_targets(self) -> None:
        """targets 和它后面的两个角色出新版本，目标文件不变。"""
        targets = self._issue("targets", Targets(targets=dict(self.targets)))
        self._snapshot = self._issue("snapshot", Snapshot(meta={"targets.json": targets}))
        self.sign_timestamp()

    def sign_timestamp(
        self, *, expires: datetime | None = None, same_version: bool = False
    ) -> None:
        """只重签 timestamp。same_version 时版本号不变：配合过去的 expires，就是一直没人重签。"""
        if same_version:
            self._versions["timestamp"] -= 1
        self._issue("timestamp", Timestamp(snapshot_meta=self._snapshot), expires=expires)

    def rotate_key(self, role: str) -> None:
        """换一把在线密钥：出新的 root，再用新密钥重签。"""
        old = self.online[role].public_key
        self.online[role] = CryptoSigner.generate_ecdsa()
        self._root.revoke_key(old.keyid, role)
        self._root.add_key(self.online[role].public_key, role)
        self._issue_root()
        self.sign_targets()

    def _put_target(self, path: str, data: bytes) -> None:
        self.targets[path] = TargetFile.from_data(path, data, ["sha256"])
        self.files[self.target_file(path)] = data

    def _issue_root(self) -> None:
        body = self._signed("root", self._root, self.offline[:_ROOT_THRESHOLD])
        self.files[f"metadata/{self._root.version}.root.json"] = body

    def _issue(self, role: str, signed: Signed, *, expires: datetime | None = None) -> MetaFile:
        body = self._signed(role, signed, [self.online[role]], expires)
        versioned = f"metadata/{signed.version}.{role}.json"
        self.files[TIMESTAMP_FILE if role == "timestamp" else versioned] = body
        return MetaFile.from_data(signed.version, body, ["sha256"])

    def _signed(
        self,
        role: str,
        signed: Signed,
        signers: list[CryptoSigner],
        expires: datetime | None = None,
    ) -> bytes:
        """签出这个角色的下一个版本。"""
        self._versions[role] += 1
        signed.version = self._versions[role]
        signed.expires = (expires or utcnow() + LIFETIMES[role]).replace(microsecond=0)
        metadata = Metadata(signed)
        for signer in signers:
            metadata.sign(signer, append=True)
        return metadata.to_bytes()


def _folder(package: SamplePackage) -> str:
    return package.sibling_target("")


# ---------------------------------------------------------------- 本机的下载域名


@dataclass(frozen=True)
class Reply:
    """换上的响应，如 Reply(500)、Reply(302, {"Location": …})。"""

    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""


class StoreServer:
    """把 repo.files 提供出来。hold() 以后的请求都卡住不回，用来排出「正在同步」的时刻。"""

    def __init__(self, repo: TufRepo) -> None:
        self.repo = repo
        self.requests: list[str] = []
        self.overrides: dict[str, Reply] = {}
        self._open = threading.Event()
        self._open.set()
        self._held = threading.Semaphore(0)
        self._http = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        self.url = f"http://127.0.0.1:{self._http.server_port}"
        self._thread = threading.Thread(
            target=self._http.serve_forever, args=(_POLL_SECONDS,), daemon=True
        )
        self._thread.start()
        self._closed = False

    def hold(self) -> None:
        self._held = threading.Semaphore(0)
        self._open.clear()

    async def wait_held(self, count: int = 1) -> None:
        """等到又有 count 个请求卡住。"""
        for _ in range(count):
            if not await asyncio.to_thread(self._held.acquire, True, _HOLD_SECONDS):
                raise TimeoutError("没有等到请求")

    def resume(self) -> None:
        self._open.set()

    def reply(self, path: str) -> Reply:
        self.requests.append(path)
        if not self._open.is_set():
            self._held.release()
            self._open.wait(_HOLD_SECONDS)
        if path in self.overrides:
            return self.overrides[path]
        body = self.repo.files.get(path)
        return Reply(HTTPStatus.NOT_FOUND) if body is None else Reply(HTTPStatus.OK, body=body)

    def settings(self, base: Settings, directory: Path, **overrides: Any) -> Settings:
        """启用仓库、直连本机的开发环境设置；root 文件写进 directory。"""
        root_file = directory / f"{self._http.server_port}.root.json"
        root_file.write_bytes(self.repo.initial_root)
        values = {
            "app_env": "dev",
            "allow_private_egress_in_dev": True,
            "toolhub_store_enabled": True,
            "toolhub_store_metadata_url": f"{self.url}/metadata/",
            "toolhub_store_targets_url": f"{self.url}/targets/",
            "toolhub_store_root_file": str(root_file),
        }
        return base.model_copy(update=values | overrides)

    def close(self) -> None:
        """停掉服务器；测「连不上」时可以提前调。"""
        if self._closed:
            return
        self._closed = True
        self.resume()
        self._http.shutdown()
        self._http.server_close()
        self._thread.join()


def _handler(server: StoreServer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            reply = server.reply(self.path.removeprefix("/"))
            self.send_response(reply.status)
            for name, value in reply.headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(reply.body)))
            self.end_headers()
            self.wfile.write(reply.body)

        def log_message(self, format: str, *args: Any) -> None:
            """不往测试输出里写访问日志。"""

    return Handler


@contextmanager
def serve_store() -> Iterator[StoreServer]:
    server = StoreServer(TufRepo())
    try:
        yield server
    finally:
        server.close()


def sync_deps(
    settings: Settings,
    factory: async_sessionmaker[AsyncSession],
    *,
    redis: FakeAsyncRedis | None = None,
) -> StoreSyncDeps:
    """run_store_sync 的依赖；要看锁的状态时传自己的 redis。"""
    locks = DistributedLockManager(redis or FakeAsyncRedis())
    return StoreSyncDeps(settings, factory, SimpleNamespace(locks=locks))
