"""启动、停止 store-worker（docs/design/store-v1.md 4.1）。"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli import main
from app.config import StoreSettings, get_settings
from app.enums import JobKind, JobStatus, TufRole
from app.jobs import cli
from app.jobs.tables import JobTable
from app.storage import Bucket
from app.tuf.keys import DEV_ONLINE_NAMES, read_public_key, write_dev_keys
from app.tuf.root_publishing import publish_root
from app.tuf.signers import UriSignerProvider
from app.tuf.state import SigningContext
from tests.conftest import make_settings
from tests.support.fakes import FakeCheckRunner
from tests.support.signing import OfflineKeys, first_root
from tests.support.storage import MemoryStorage

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
def fresh_settings() -> Iterator[None]:
    """get_settings 有缓存，前后都清掉。"""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_every_kind_of_job_has_one_lane() -> None:
    """漏了哪一类，它的任务就永远没有人取。"""
    assert sorted(kind for lane in cli.LANES for kind in lane) == sorted(JobKind)


def test_start_lists_every_missing_setting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = make_settings(tuf_snapshot_signer="file2:snapshot.pem")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    assert main(["worker"]) == 1
    assert capsys.readouterr().err.splitlines() == [
        "缺少 STORE_TUF_TARGETS_SIGNER",
        "缺少 STORE_TUF_TIMESTAMP_SIGNER",
    ]


@pytest.mark.security
@pytest.mark.usefixtures("fresh_settings")
def test_invalid_settings_are_reported_without_their_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("STORE_DATABASE_URL", "postgresql+psycopg://store@db.test/store")
    monkeypatch.setenv("STORE_SESSION_SECRET_KEY", "test-secret-short")
    assert main(["worker"]) == 1
    error = capsys.readouterr().err
    assert "STORE_SESSION_SECRET_KEY 长度不得少于 32 个字符" in error
    assert "test-secret-short" not in error


async def _publish_first_root(ctx: SigningContext, directory: Path) -> None:
    online = {
        TufRole(name): read_public_key(str(directory / f"{name}.pub.pem"), lambda _name: "")
        for name in DEV_ONLINE_NAMES
    }
    await publish_root(ctx, first_root(OfflineKeys(), online))


async def _wait_for_timestamp(storage: MemoryStorage, version: int) -> None:
    async with asyncio.timeout(20):
        while True:
            data = storage.objects.get((Bucket.PUBLIC, "metadata/timestamp.json"), b"")
            if f'"version":{version}}}'.encode() in data:
                return
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
async def test_worker_runs_until_told_to_stop(
    pg_url: str,
    db: Factory,
    storage: MemoryStorage,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    signum: signal.Signals,
) -> None:
    """用文件里的开发密钥真的跑一遍：发布出第一套元数据、投递重签，收到信号后跑完退出。"""
    write_dev_keys(tmp_path, "test-secret-value-01")
    signers = {
        f"tuf_{name}_signer": f"file2:{(tmp_path / f'{name}.pem').as_posix()}"
        for name in DEV_ONLINE_NAMES
    }
    settings: StoreSettings = make_settings(
        database_url=pg_url, worker_poll_seconds=0.02, **signers
    )
    monkeypatch.setattr(cli, "S3PackageStorage", lambda _settings: storage)
    monkeypatch.setattr(cli, "build_check_runner", lambda _settings: FakeCheckRunner())
    ctx = SigningContext(settings, db, storage, UriSignerProvider(settings.signer_uris()))
    await _publish_first_root(ctx, tmp_path)

    before = signal.getsignal(signum)
    serving = asyncio.create_task(cli.serve(settings))
    await _wait_for_timestamp(storage, 1)
    signal.raise_signal(signum)
    async with asyncio.timeout(20):
        await serving
    assert signal.getsignal(signum) is before
    async with db() as session:
        jobs = {job.kind: job for job in await session.scalars(select(JobTable))}
    assert jobs[JobKind.PUBLISH_CHANGES].status == JobStatus.DONE.value
    assert jobs[JobKind.RESIGN].status != JobStatus.RUNNING.value, "手上的跑完才退出"


async def test_second_signal_gets_the_original_handler() -> None:
    """第一次只是请它停；再来一次照原来的处理，默认是立刻退出。"""
    received: list[int] = []
    original = signal.signal(signal.SIGTERM, lambda signum, _frame: received.append(signum))
    try:
        stop = asyncio.Event()
        with cli.stop_on_signals(stop):
            signal.raise_signal(signal.SIGTERM)
            async with asyncio.timeout(5):
                await stop.wait()
            assert received == []
            signal.raise_signal(signal.SIGTERM)
        assert received == [signal.SIGTERM]
    finally:
        signal.signal(signal.SIGTERM, original)
