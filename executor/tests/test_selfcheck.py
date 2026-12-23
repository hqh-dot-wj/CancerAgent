"""启动自检（第 3 节）：运行时注册和参数、运行镜像、runsc 的发布日期。"""

from __future__ import annotations

import pytest

from app.sandbox.driver import DriverError, RuntimeInfo
from app.sandbox.fake import DEFAULT_RUNTIMES, FakeDriver
from app.sandbox.selfcheck import run_selfcheck, runsc_arg_problems
from tests.support import PINNED_RELEASE, TEST_IMAGE, fake_runsc_version, make_settings

RUNSC_SETTINGS = make_settings(sandbox_runtime="runsc", runsc_min_release=PINNED_RELEASE)


async def _version(output: bytes) -> bytes:
    return output


async def test_runc_mode_needs_only_runc_and_the_image() -> None:
    check = await run_selfcheck(FakeDriver(), make_settings())
    assert check.problems == ()
    assert check.image_id is not None
    missing = FakeDriver(runtimes={"runsc": DEFAULT_RUNTIMES["runsc"]})
    assert (await run_selfcheck(missing, make_settings())).problems == (
        "Docker 里没有 runc 运行时",
    )


async def test_runsc_mode_passes_with_registered_runtimes_and_new_enough_release() -> None:
    check = await run_selfcheck(FakeDriver(), RUNSC_SETTINGS, read_version=fake_runsc_version)
    assert check.problems == ()


@pytest.mark.parametrize(
    ("min_release", "output", "expected"),
    [
        ("", b"runsc version release-20250601.0", "没有钉住"),
        ("20260101", b"runsc version release-20250601.0", "早于"),
        (PINNED_RELEASE, b"runsc version 0.0.0", "没有发布日期"),
    ],
)
async def test_runsc_release_problems(min_release: str, output: bytes, expected: str) -> None:
    settings = make_settings(sandbox_runtime="runsc", runsc_min_release=min_release)

    async def read(path: str) -> bytes:
        return output

    check = await run_selfcheck(FakeDriver(), settings, read_version=read)
    assert len(check.problems) == 1
    assert expected in check.problems[0]


async def test_unreadable_runsc_version_is_a_problem() -> None:
    async def broken(path: str) -> bytes:
        raise FileNotFoundError(path)

    check = await run_selfcheck(FakeDriver(), RUNSC_SETTINGS, read_version=broken)
    assert check.problems == ("读不到 runsc 的版本：FileNotFoundError",)


async def test_missing_runtime_and_wrong_path_are_problems() -> None:
    runtimes = {"runsc": RuntimeInfo(path="/opt/runsc", args=("--network=none",))}
    check = await run_selfcheck(
        FakeDriver(runtimes=runtimes), RUNSC_SETTINGS, read_version=fake_runsc_version
    )
    assert "Docker 里没有注册运行时 runsc-egress" in check.problems
    assert "运行时 runsc 的路径不是 /usr/local/bin/runsc" in check.problems


@pytest.mark.parametrize(
    ("args", "egress", "fragment"),
    [
        (("--network=host",), False, "--network=none"),
        ((), False, "--network=none"),
        (("--network=none", "--host-uds=open"), False, "--host-uds 要是 none"),
        (("--network=none",), True, "--host-uds 要是 open"),
        (("--network=none", "--allow-flag-override"), False, "allow-flag-override"),
        (("--network=none", "--net-raw=true"), False, "net-raw"),
        (("--network=none", "--TESTONLY-unsafe-nonroot=true"), False, "testonly-unsafe-nonroot"),
        (("--network=none", "--ignore-cgroups"), False, "ignore-cgroups"),
    ],
)
def test_runsc_arg_rules(args: tuple[str, ...], egress: bool, fragment: str) -> None:
    problems = runsc_arg_problems("runsc", args, egress=egress)
    assert any(fragment in problem for problem in problems), problems


def test_runsc_args_that_are_explicitly_off_are_fine() -> None:
    args = ("--platform=systrap", "--network=none", "--net-raw=false", "--oci-seccomp=0")
    assert runsc_arg_problems("runsc", args, egress=False) == []


async def test_missing_image_is_pulled_once() -> None:
    driver = FakeDriver(missing_images=[TEST_IMAGE])
    check = await run_selfcheck(driver, make_settings())
    assert driver.pulled == [TEST_IMAGE]
    assert check.problems == ()
    assert check.image_id is not None


async def test_pull_failure_and_missing_image_setting_are_problems() -> None:
    driver = FakeDriver(missing_images=[TEST_IMAGE])
    driver.fail["pull"] = DriverError("pull", "manifest unknown")
    check = await run_selfcheck(driver, make_settings())
    assert check.image_id is None
    assert check.problems == (f"运行镜像 {TEST_IMAGE} 拿不到：manifest unknown",)
    empty = await run_selfcheck(FakeDriver(), make_settings(runtime_image=""))
    assert empty.problems == ("没有配置运行镜像（EXECUTOR_RUNTIME_IMAGE）",)


async def test_unreachable_docker_is_a_single_problem() -> None:
    driver = FakeDriver()
    driver.fail["info"] = DriverError("info", "Cannot connect")
    check = await run_selfcheck(driver, make_settings())
    assert check.problems == ("连不上 Docker：Cannot connect",)
    assert check.image_id is None
