"""运行时装配（第 3 节、5.6）：基线和自检、启动清理、就绪、维护、关闭。"""

from __future__ import annotations

import logging

import pytest

from app.sandbox.driver import managed_labels
from app.sandbox.fake import FakeDriver
from app.sandbox.reaper import UNKNOWN_GRACE_S
from app.service import ExecutorService, StartupRefused
from tests.support import PINNED_RELEASE, fake_runsc_version, make_settings

UNIT = {"agentplatform.test": "unit"}
UNIT_SETTING = ("agentplatform.test=unit",)


def _production(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "app_env": "prod",
        "sandbox_driver": "docker",
        "sandbox_runtime": "runsc",
        "runtime_image": "registry.example/sandbox@sha256:" + "a" * 64,
        "require_mtls": True,
        "tls_cert_file": "/etc/executor/tls.crt",
        "tls_key_file": "/etc/executor/tls.key",
        "tls_client_ca_file": "/etc/executor/client-ca.crt",
        "runsc_min_release": PINNED_RELEASE,
    }
    values.update(overrides)
    return values


async def _started(driver: FakeDriver, labels: dict[str, str]) -> str:
    container_id = await driver.create({"Labels": labels})
    await driver.start(container_id)
    return container_id


async def test_dev_with_problems_starts_but_is_not_ready() -> None:
    service = ExecutorService(make_settings(runtime_image=""), FakeDriver())
    await service.start()
    assert service.ready is False
    assert "没有配置运行镜像（EXECUTOR_RUNTIME_IMAGE）" in service.problems
    assert service.pools is None
    assert service.pool_status() == []
    await service.close()


async def test_production_refuses_baseline_problems_before_touching_docker() -> None:
    driver = FakeDriver()
    service = ExecutorService(make_settings(app_env="prod"), driver)
    with pytest.raises(StartupRefused) as caught:
        await service.start()
    assert "生产和预发只能用 runsc，runc 只在开发环境可用" in caught.value.problems
    assert sum(driver.calls.values()) == 0


async def test_production_refuses_selfcheck_problems() -> None:
    settings = make_settings(**_production(runsc_min_release=""))
    with pytest.raises(StartupRefused) as caught:
        await ExecutorService(settings, FakeDriver()).start(read_version=fake_runsc_version)
    assert caught.value.problems == ("没有钉住 runsc 的发布日期（EXECUTOR_RUNSC_MIN_RELEASE）",)


async def test_production_with_clean_selfcheck_becomes_ready() -> None:
    service = ExecutorService(make_settings(**_production()), FakeDriver())
    await service.start(read_version=fake_runsc_version)
    assert service.ready is True
    assert service.problems == []
    assert service.pools is not None
    await service.pools.settle()
    assert [p.idle for p in service.pool_status()] == [2, 2]
    assert [p.key for p in service.pool_status()] == ["runsc/256", "runsc/512"]
    await service.close()


async def test_startup_removes_only_our_leftover_containers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="app")
    driver = FakeDriver()
    leftover = await _started(driver, managed_labels(UNIT))
    foreign = await _started(driver, managed_labels({"agentplatform.test": "x2"}))
    service = ExecutorService(make_settings(extra_labels=UNIT_SETTING), driver)
    await service.start()
    assert leftover not in driver.containers
    assert foreign in driver.containers
    assert "runtime=runc：开发模式" in caplog.text
    await service.close()
    assert set(driver.containers) == {foreign}


async def test_tick_sweeps_follows_image_and_logs_summary(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="app")
    wall = [1_700_000_000.0]
    driver = FakeDriver(wall=lambda: wall[0])
    settings = make_settings(memory_tiers_mb=(256,), extra_labels=UNIT_SETTING)
    service = ExecutorService(settings, driver)
    await service.start()
    pools = service.pools
    assert pools is not None
    await pools.settle()
    assert pools.idle_counts() == {"runc/256": 2}
    stranger = await _started(driver, managed_labels(UNIT))
    wall[0] += UNKNOWN_GRACE_S + 1
    driver.image_ids[settings.runtime_image] = "sha256:rebuilt"
    old_ids = {sandbox.id for sandbox in pools.live()}
    await service.tick()
    assert stranger not in driver.containers
    assert pools.image == "sha256:rebuilt"
    await pools.settle()
    assert old_ids.isdisjoint(driver.containers)
    await pools.settle()
    assert pools.idle_counts() == {"runc/256": 2}
    assert "summary idle=runc/256:" in caplog.text
    await service.close()
    assert driver.containers == {}
