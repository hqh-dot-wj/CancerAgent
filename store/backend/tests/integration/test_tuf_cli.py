"""从零建好签名索引，再续期、换在线密钥，全程用 store-cli（docs/design/store-v1.md 5.5）。"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli import main
from app.config import get_settings
from app.enums import TufRole
from app.jobs.context import JobContext, JobRun
from app.tuf import commands
from app.tuf.commands import read_root
from app.tuf.job import handle_publish_changes
from app.tuf.keys import write_dev_keys
from app.tuf.signers import UriSignerProvider
from tests.support.fakes import FakeCheckRunner, FakeTxtResolver
from tests.support.signing import Client, PublicServer, serve_public
from tests.support.storage import MemoryStorage

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]
PASSPHRASE = "test-secret-value-01"
ONLINE = (TufRole.TARGETS, TufRole.SNAPSHOT, TufRole.TIMESTAMP)


@pytest.fixture
def server(storage: MemoryStorage) -> Iterator[PublicServer]:
    with serve_public(storage) as running:
        yield running


@pytest.fixture
def keys(
    pg_url: str, storage: MemoryStorage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """环境变量照 store-worker 的配，只有对象存储换成内存的。返回放密钥的目录。"""
    monkeypatch.chdir(tmp_path)  # 免得读到开发者自己的 .env
    monkeypatch.setenv("STORE_DATABASE_URL", pg_url)
    monkeypatch.setenv("STORE_SESSION_SECRET_KEY", "test-secret-value-02-test-secret-value-02")
    monkeypatch.setenv("STORE_TUF_KEY_PASSPHRASE", PASSPHRASE)
    monkeypatch.setattr(commands, "S3PackageStorage", lambda _settings: storage)
    get_settings.cache_clear()
    yield tmp_path / "keys"
    get_settings.cache_clear()


def _use_signer(monkeypatch: pytest.MonkeyPatch, role: str, uri: str) -> None:
    monkeypatch.setenv(f"STORE_TUF_{role.upper()}_SIGNER", uri)
    get_settings.cache_clear()


async def _run(*args: str | Path, expect: int = 0) -> None:
    """命令自己起事件循环，放到线程里跑。"""
    assert await asyncio.to_thread(main, [str(arg) for arg in args]) == expect


async def _publish_changes(db: Factory, storage: MemoryStorage) -> None:
    """store-worker 用配置里的签名器跑一次发布。"""
    settings = get_settings()
    ctx = JobContext(
        settings=settings,
        session_factory=db,
        storage=storage,
        checker=FakeCheckRunner(),
        dns=FakeTxtResolver(),
        signers=UriSignerProvider(settings.signer_uris()),
    )
    await handle_publish_changes(ctx, JobRun(payload={}, attempt=1, is_last=False))


async def _sign(keys: Path, root: Path, *previous: str | Path) -> None:
    for name in ("root-1", "root-2"):
        await _run("tuf", "root", "sign", root, "--key", keys / f"{name}.pem", *previous)


async def _create_repository(
    keys: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Path:
    """dev-keys → init → sign 两次 → publish。返回第 1 版 root。"""
    await _run("tuf", "dev-keys", "--out", keys)
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("STORE_")]
    assert len(lines) == 3
    for line in lines:
        name, _, uri = line.partition("=")
        monkeypatch.setenv(name, uri)
    get_settings.cache_clear()

    root = keys / "1.root.json"
    offline = [f"--root-key={keys / f'root-{number}.pub.pem'}" for number in (1, 2, 3)]
    online = [f"--{role.value}={keys / f'{role.value}.pub.pem'}" for role in ONLINE]
    await _run("tuf", "root", "init", *offline, *online, "--out", root)
    assert "还差 2 个签名" in capsys.readouterr().out
    await _sign(keys, root)
    assert "这一版 root 要求的签名够了" in capsys.readouterr().out
    await _run("tuf", "root", "publish", root)
    return root


async def test_from_nothing_to_a_synced_client(
    keys: Path,
    db: Factory,
    storage: MemoryStorage,
    server: PublicServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = await _create_repository(keys, monkeypatch, capsys)
    assert "第 1 版 root 已发布" in capsys.readouterr().out
    await _run("tuf", "root", "publish", root)
    assert "第 1 版 root 早就发布过了" in capsys.readouterr().out
    await _publish_changes(db, storage)
    assert Client(server, read_root(root), tmp_path).sync().catalog() == []


async def test_renewal_and_rotation(
    keys: Path,
    db: Factory,
    storage: MemoryStorage,
    server: PublicServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """续期、换 targets 的密钥各走一遍，拿着第 1 版 root 的客户端一直能同步。"""
    first = await _create_repository(keys, monkeypatch, capsys)
    await _publish_changes(db, storage)
    client = Client(server, read_root(first), tmp_path).sync()

    second = keys / "2.root.json"
    await _run("tuf", "root", "init", "--from", first, "--out", second)
    await _sign(keys, second, "--from", first)
    await _run("tuf", "root", "publish", second)
    assert "第 2 版 root 已发布" in capsys.readouterr().out
    client.sync()

    write_dev_keys(keys / "new", PASSPHRASE)
    signer = f"file2:{(keys / 'new' / 'targets.pem').as_posix()}"
    third = keys / "3.root.json"
    await _run("tuf", "online", "rotate", "--role", "targets", "--signer", signer, "--out", third)
    await _sign(keys, third)
    capsys.readouterr()
    await _run("tuf", "root", "publish", third, expect=1)
    error = capsys.readouterr().err
    assert "STORE_TUF_TARGETS_SIGNER：签名器的私钥和 root 里的公钥对不上" in error

    _use_signer(monkeypatch, "targets", signer)
    await _run("tuf", "root", "publish", third)
    assert capsys.readouterr().out.splitlines() == [
        "第 3 版 root 已发布",
        "重签了 targets、snapshot、timestamp",
    ]
    client.sync()
    await _publish_changes(db, storage)
    assert client.sync().catalog() == []


async def test_rotate_before_the_first_root_is_refused(
    keys: Path, db: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    write_dev_keys(keys, PASSPHRASE)
    args = ("--role", "targets", "--signer", keys / "targets.pub.pem", "--out", "x.json")
    await _run("tuf", "online", "rotate", *args, expect=1)
    assert "还没有 root" in capsys.readouterr().err
