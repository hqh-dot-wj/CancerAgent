"""运行环境清单（store-v1.md 8.3）：写法检查、自检、GET /v1/runtimes、跟着镜像换。"""

from __future__ import annotations

import io
import json
import logging
import tarfile
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.generated.executor.v1 import executor_pb2
from app.main import create_app
from app.runtimes import RUNTIME_FILE, Distribution, ManifestError, parse_manifest
from app.sandbox.docker import IMAGE_FILE_MAX_BYTES, _DockerStream, _single_file
from app.sandbox.driver import DriverError
from app.sandbox.fake import DEFAULT_RUNTIME, FakeDriver
from app.sandbox.selfcheck import run_selfcheck
from app.service import ExecutorService
from app.transport import PROTOBUF_MEDIA_TYPE
from tests.support import TEST_IMAGE, make_settings

MANIFEST: dict[str, Any] = {
    "name": "python-3.13",
    "python_version": "3.13.18",
    "distributions": [
        {"name": "httpx", "version": "0.28.1"},
        {"name": "python-docx", "version": "1.2.0"},
    ],
}


def _raw(**fields: Any) -> bytes:
    return json.dumps({**MANIFEST, **fields}).encode()


def _driver(**files: bytes) -> FakeDriver:
    driver = FakeDriver()
    driver.image_files = {RUNTIME_FILE: files["manifest"]} if files else {}
    return driver


# ---------------------------------------------------------------- 写法


def test_valid_manifest() -> None:
    manifest = parse_manifest(_raw())
    assert (manifest.name, manifest.python_version) == ("python-3.13", "3.13.18")
    assert manifest.distributions[1] == Distribution("python-docx", "1.2.0")
    message = manifest.message()
    assert message.distributions[0] == executor_pb2.Distribution(name="httpx", version="0.28.1")


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"[]",
        b"{}",
        b"\xff",
        _raw(extra=1),
        _raw(name="python-3.12"),
        _raw(name=None),
        _raw(python_version="3.13"),
        _raw(python_version="3.13.0rc1"),
        _raw(python_version=3.13),
        _raw(distributions={}),
        _raw(distributions=["httpx"]),
        _raw(distributions=[{"name": "httpx"}]),
        _raw(distributions=[{"name": "httpx", "version": "0.28.1", "hash": "x"}]),
        _raw(distributions=[{"name": "Python-Docx", "version": "1.2.0"}]),
        _raw(distributions=[{"name": "python_docx", "version": "1.2.0"}]),
        _raw(distributions=[{"name": "python--docx", "version": "1.2.0"}]),
        _raw(distributions=[{"name": "httpx", "version": ""}]),
        _raw(distributions=[{"name": "httpx", "version": "v1"}]),
        _raw(distributions=list(reversed(MANIFEST["distributions"]))),
        _raw(distributions=[MANIFEST["distributions"][0]] * 2),
    ],
)
def test_malformed_manifests(raw: bytes) -> None:
    with pytest.raises(ManifestError):
        parse_manifest(raw)


# ---------------------------------------------------------------- 自检


async def test_selfcheck_reads_the_manifest_from_the_image() -> None:
    check = await run_selfcheck(_driver(manifest=_raw()), make_settings())
    assert check.problems == ()
    assert check.runtime == parse_manifest(_raw())


@pytest.mark.parametrize("driver", [_driver(), _driver(manifest=_raw(name="x"))])
async def test_selfcheck_fails_without_a_usable_manifest(driver: FakeDriver) -> None:
    check = await run_selfcheck(driver, make_settings())
    assert check.runtime is None
    assert len(check.problems) == 1
    assert check.problems[0].startswith("运行镜像里的运行环境清单不可用：")


async def test_manifest_is_not_read_without_an_image() -> None:
    driver = FakeDriver()
    check = await run_selfcheck(driver, make_settings(runtime_image=""))
    assert check.runtime is None
    assert driver.calls["read_image_file"] == 0


# ---------------------------------------------------------------- 接口


def test_runtimes_endpoint_speaks_both_protocols() -> None:
    app = create_app(settings=make_settings(), driver=_driver(manifest=_raw()))
    with TestClient(app) as client:
        resp = client.get("/v1/runtimes", headers={"Accept": PROTOBUF_MEDIA_TYPE})
        assert resp.status_code == 200
        assert resp.headers["content-type"] == PROTOBUF_MEDIA_TYPE
        message = executor_pb2.ListRuntimesResponse.FromString(resp.content)
        assert list(message.runtimes) == [parse_manifest(_raw()).message()]
        assert client.get("/v1/runtimes").json() == {"runtimes": [MANIFEST]}


def test_runtimes_endpoint_when_not_ready() -> None:
    with TestClient(create_app(settings=make_settings(), driver=_driver())) as client:
        assert client.get("/readyz").status_code == 503
        resp = client.get("/v1/runtimes", headers={"Accept": PROTOBUF_MEDIA_TYPE})
        assert (resp.status_code, resp.json()["code"]) == (503, "EXECUTOR_NOT_READY")


# ---------------------------------------------------------------- 跟镜像


async def test_rebuilt_image_brings_its_own_manifest(caplog: pytest.LogCaptureFixture) -> None:
    """清单读不出来就先不换镜像：换过去以后，报给平台的库和实际的对不上。"""
    caplog.set_level(logging.WARNING, logger="app")
    driver = _driver(manifest=_raw())
    service = ExecutorService(make_settings(warm_pool_size=0), driver)
    await service.start()
    pools, executions = service.pools, service.executions
    assert pools is not None
    assert executions is not None
    before = pools.image
    assert executions.runtimes == ("python-3.13",)
    await service.tick()
    assert driver.calls["read_image_file"] == 1

    driver.image_ids[TEST_IMAGE] = "sha256:rebuilt"
    driver.image_files = {}
    await service.tick()
    assert pools.image == before
    assert service.runtime == parse_manifest(_raw())
    assert "先不换" in caplog.text

    driver.image_files = {
        RUNTIME_FILE: _raw(name="python-3.14", python_version="3.14.1", distributions=[])
    }
    await service.tick()
    assert pools.image == "sha256:rebuilt"
    assert service.runtime is not None
    assert service.runtime.name == "python-3.14"
    assert executions.runtimes == ("python-3.14",)
    await service.close()


def test_default_fake_manifest_is_valid() -> None:
    assert parse_manifest(json.dumps(DEFAULT_RUNTIME).encode()).name == "python-3.13"


# ---------------------------------------------------------------- Docker 驱动里不要 Docker 的部分


def _taken(member: tarfile.TarInfo | None, content: bytes = b"") -> bytes:
    """把一个条目打成 Docker 给的那种 tar，再从里面取文件。"""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        if member is not None:
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    buffer.seek(0)
    with tarfile.open(fileobj=buffer) as archive:
        return _single_file(archive)


def test_only_a_small_regular_file_is_taken_from_the_archive() -> None:
    assert _taken(tarfile.TarInfo("runtime.json"), b"{}") == b"{}"
    link = tarfile.TarInfo("runtime.json")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc/hostname"
    with pytest.raises(DriverError, match="不是普通文件"):
        _taken(link)
    with pytest.raises(DriverError, match="不是普通文件"):
        _taken(None)
    with pytest.raises(DriverError, match="超过"):
        _taken(tarfile.TarInfo("runtime.json"), bytes(IMAGE_FILE_MAX_BYTES + 1))


async def test_writing_to_a_lost_connection_is_a_driver_error() -> None:
    """aiodocker 用断言检查连接：运行器在收包的中途退出时，不能变成 500。"""

    class _Lost:
        async def write_in(self, data: bytes) -> None:
            raise AssertionError

    stream: Any = _Lost()
    with pytest.raises(DriverError, match="断开"):
        await _DockerStream(stream).write(b"x")
