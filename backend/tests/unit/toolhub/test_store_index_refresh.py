"""刷新签名索引（docs/design/store-v1.md 5.5、6.2、14.1「签名索引」、14.2「回滚和冻结」）。

元数据都是测试里现签的，从本机的 HTTP 服务器取，见 tests/helpers/tuf_repo.py。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from http import HTTPStatus
from pathlib import Path

import pytest
from securesystemslib.signer import CryptoSigner

from app.core.config import Settings
from app.core.utils import utcnow
from app.toolhub.enums import StoreSyncError
from app.toolhub.store_client import refresh
from app.toolhub.store_client.failures import StoreSyncFailedError
from app.toolhub.store_client.fetcher import StoreAccess
from app.toolhub.store_client.refresh import FetchedIndex, KnownIndex, fetch_index
from tests.helpers.agentpkg import flip_byte, function_package
from tests.helpers.tuf_repo import (
    CATALOG,
    REVOCATIONS,
    TIMESTAMP_FILE,
    Reply,
    StoreServer,
    TufRepo,
    serve_store,
)

pytestmark = pytest.mark.unit

DIRECT = StoreAccess(proxy_url=None, ca_bundle=None, pinned=())
NOTHING = KnownIndex(bodies={}, catalog_sha256=None, revocations_sha256=None)
PACKAGE = function_package("1.0.0")


@pytest.fixture
def store() -> Iterator[StoreServer]:
    with serve_store() as server:
        server.repo.publish(PACKAGE)
        yield server


@pytest.fixture
def settings(store: StoreServer, test_settings: Settings, tmp_path: Path) -> Settings:
    return store.settings(test_settings, tmp_path)


def _known(fetched: FetchedIndex) -> KnownIndex:
    """这一次的结果存进库以后，下一次开始时拿到的。"""
    return KnownIndex(fetched.bodies, fetched.catalog_sha256, fetched.revocations_sha256)


def _failure(settings: Settings, known: KnownIndex = NOTHING) -> StoreSyncFailedError:
    with pytest.raises(StoreSyncFailedError) as caught:
        fetch_index(settings, DIRECT, known)
    return caught.value


def test_first_refresh_starts_from_the_shipped_root(store: StoreServer, settings: Settings) -> None:
    """库里什么都没有时，从 TOOLHUB_STORE_ROOT_FILE 开始信任，取回全部内容。"""
    fetched = fetch_index(settings, DIRECT, NOTHING)
    assert fetched.versions == {"root": 1, "timestamp": 2, "snapshot": 2, "targets": 2}
    assert fetched.bodies["root"] == store.repo.initial_root
    assert fetched.bodies["timestamp"] == store.repo.files[TIMESTAMP_FILE]
    # 四个角色里 timestamp 的有效期最短，一天
    assert timedelta(hours=23) < fetched.expires_at - utcnow() <= timedelta(days=1)
    assert fetched.rows is not None
    assert [row["version"] for row in fetched.rows.versions] == ["1.0.0"]


def test_documents_are_downloaded_only_when_they_changed(
    store: StoreServer, settings: Settings
) -> None:
    """只重签、内容没变时，除了元数据什么都不下载，也不用改目录。"""
    known = _known(fetch_index(settings, DIRECT, NOTHING))
    store.requests.clear()
    store.repo.sign_targets()

    fetched = fetch_index(settings, DIRECT, known)
    assert fetched.rows is None
    assert (fetched.versions["targets"], fetched.catalog_sha256) == (3, known.catalog_sha256)
    assert [path for path in store.requests if path.startswith("targets/")] == []

    store.repo.revoke(PACKAGE)
    assert fetch_index(settings, DIRECT, _known(fetched)).rows is not None


def _served(repo: TufRepo) -> dict[str, str]:
    return {
        "timestamp": TIMESTAMP_FILE,
        "snapshot": "metadata/2.snapshot.json",
        "targets": "metadata/2.targets.json",
        "catalog": repo.target_file(CATALOG),
        "revocations": repo.target_file(REVOCATIONS),
    }


@pytest.mark.parametrize("name", ["timestamp", "snapshot", "targets", "catalog", "revocations"])
@pytest.mark.parametrize("position", [0.1, 0.5, 0.9])
def test_a_single_changed_byte_is_refused(
    store: StoreServer, settings: Settings, name: str, position: float
) -> None:
    path = _served(store.repo)[name]
    body = store.repo.files[path]
    store.repo.files[path] = flip_byte(body, int(len(body) * position))
    assert _failure(settings).code == StoreSyncError.STORE_METADATA_INVALID


def test_older_metadata_is_refused(store: StoreServer, settings: Settings) -> None:
    """服务器整个换回上一版：签名都对，靠版本号发现。"""
    older = dict(store.repo.files)
    store.repo.revoke(PACKAGE)
    known = _known(fetch_index(settings, DIRECT, NOTHING))
    store.repo.files = older
    failure = _failure(settings, known)
    assert failure.code == StoreSyncError.STORE_METADATA_INVALID
    assert str(failure) == "签名元数据的版本号不对，可能被换成了旧版本"


def test_older_snapshot_under_a_new_name_is_refused(store: StoreServer, settings: Settings) -> None:
    older = store.repo.files["metadata/2.snapshot.json"]
    store.repo.sign_targets()
    store.repo.files["metadata/3.snapshot.json"] = older
    assert _failure(settings).code == StoreSyncError.STORE_METADATA_INVALID


def test_frozen_index_is_refused_once_it_expires(store: StoreServer, settings: Settings) -> None:
    """服务器一直给同一份 timestamp：信任的和收到的是同一版，过了有效期就报过期，不会一直用下去。"""
    known = _known(fetch_index(settings, DIRECT, NOTHING))
    store.repo.sign_timestamp(expires=utcnow() - timedelta(hours=1), same_version=True)
    frozen = store.repo.files[TIMESTAMP_FILE]
    failure = _failure(settings, replace(known, bodies={**known.bodies, "timestamp": frozen}))
    assert failure.code == StoreSyncError.STORE_METADATA_EXPIRED
    assert str(failure) == "仓库的签名元数据已经过期"


def test_expired_timestamp_is_refused(store: StoreServer, settings: Settings) -> None:
    """版本号是新的，有效期已经过了。"""
    known = _known(fetch_index(settings, DIRECT, NOTHING))
    store.repo.sign_timestamp(expires=utcnow() - timedelta(hours=1))
    for trusted in (known, NOTHING):
        assert _failure(settings, trusted).code == StoreSyncError.STORE_METADATA_EXPIRED


@pytest.mark.parametrize("role", ["timestamp", "snapshot", "targets"])
def test_key_that_is_not_in_root_is_refused(
    store: StoreServer, settings: Settings, role: str
) -> None:
    store.repo.online[role] = CryptoSigner.generate_ecdsa()
    store.repo.sign_targets()
    failure = _failure(settings)
    assert (failure.code, str(failure)) == (
        StoreSyncError.STORE_METADATA_INVALID,
        "签名元数据的签名不对",
    )


@pytest.mark.parametrize("role", ["timestamp", "targets"])
def test_refresh_follows_root_rotation(store: StoreServer, settings: Settings, role: str) -> None:
    """换过在线密钥以后，从上次信任的 root，或者从最初的 root，都能接着同步。"""
    known = _known(fetch_index(settings, DIRECT, NOTHING))
    store.repo.rotate_key(role)
    store.repo.rotate_key(role)
    for trusted in (known, NOTHING):
        fetched = fetch_index(settings, DIRECT, trusted)
        assert fetched.versions["root"] == 3
        assert fetched.bodies["root"] == store.repo.files["metadata/3.root.json"]


def test_new_root_needs_the_offline_keys(store: StoreServer, settings: Settings) -> None:
    """只签了一把离线密钥的 root 不够门限，不接受。"""
    store.repo.offline = [CryptoSigner.generate_ecdsa(), *store.repo.offline[1:]]
    store.repo.rotate_key("timestamp")
    assert _failure(settings).code == StoreSyncError.STORE_METADATA_INVALID


def test_root_of_another_store_is_refused(store: StoreServer, settings: Settings) -> None:
    Path(settings.toolhub_store_root_file or "").write_bytes(TufRepo().initial_root)
    assert _failure(settings).code == StoreSyncError.STORE_METADATA_INVALID


def test_missing_root_file_is_reported_without_its_path(settings: Settings) -> None:
    broken = settings.model_copy(update={"toolhub_store_root_file": "/no/such/root.json"})
    failure = _failure(broken)
    assert failure.code == StoreSyncError.STORE_METADATA_INVALID
    assert str(failure) == "读不到 TOOLHUB_STORE_ROOT_FILE 指定的文件"


def test_index_without_the_catalog_is_refused(store: StoreServer, settings: Settings) -> None:
    del store.repo.targets[CATALOG]
    store.repo.sign_targets()
    assert str(_failure(settings)) == "签名索引里没有 catalog/v1/index.json"


def test_oversized_catalog_is_not_downloaded(
    store: StoreServer, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(refresh, "CATALOG_MAX_BYTES", 10)
    assert _failure(settings).code == StoreSyncError.STORE_METADATA_INVALID
    assert [path for path in store.requests if path.startswith("targets/")] == []


# ---------------------------------------------------------------- 连不上


def _stop(store: StoreServer) -> None:
    store.close()


def _broken(store: StoreServer) -> None:
    store.overrides[TIMESTAMP_FILE] = Reply(HTTPStatus.INTERNAL_SERVER_ERROR)


def _redirected(store: StoreServer) -> None:
    moved = {"Location": f"{store.url}/elsewhere/timestamp.json"}
    store.overrides[TIMESTAMP_FILE] = Reply(HTTPStatus.FOUND, moved)


@pytest.mark.parametrize(
    ("trouble", "message"),
    [
        (_stop, "连不上仓库"),
        (_broken, "仓库返回 HTTP 500"),
        (_redirected, "仓库返回 HTTP 302"),
    ],
    ids=["stopped", "http-500", "redirect"],
)
def test_unreachable_store(
    store: StoreServer, settings: Settings, trouble: Callable[[StoreServer], None], message: str
) -> None:
    """说明里没有地址；重定向不跟随，当作失败。"""
    trouble(store)
    failure = _failure(settings)
    assert (failure.code, str(failure)) == (StoreSyncError.STORE_UNREACHABLE, message)
    assert "elsewhere/timestamp.json" not in store.requests
