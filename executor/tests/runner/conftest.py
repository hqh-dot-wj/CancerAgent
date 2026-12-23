"""运行器测试的夹具。

- child_python：linux 测试在进程内调 runner.runner.execute，子进程用 python -I 起，
  不看 PYTHONPATH 和当前目录。这里建一个只含标准库的 venv，在它的 site-packages 里放一个 .pth
  指向 executor/，子进程才找得到 runner 包，和镜像里的装法一样；
- sandbox：sandbox 测试用的 Docker 客户端、运行镜像和运行时。runc、runsc 各跑一遍，
  runsc 那一份另带 gvisor 标记；Docker 没注册这个运行时就跳过。
"""

from __future__ import annotations

import sys
import sysconfig
import venv
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import aiodocker
import pytest

from tests.runner.helpers import Sandbox

EXECUTOR_DIR = Path(__file__).resolve().parents[2]
PTH_NAME = "agentplatform_runner.pth"
RUNC = "runc"
RUNSC = "runsc"


@pytest.fixture(scope="session")
def child_python(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """装好 runner 包的解释器（只有标准库）。"""
    home = tmp_path_factory.mktemp("child-venv")
    venv.EnvBuilder(with_pip=False, symlinks=True).create(home)
    base = {"base": str(home), "platbase": str(home)}
    site_packages = Path(sysconfig.get_path("purelib", scheme="venv", vars=base))
    (site_packages / PTH_NAME).write_text(f"{EXECUTOR_DIR}\n", encoding="utf-8", newline="\n")
    return home / "bin" / "python"


@pytest.fixture
def user_module() -> Iterator[None]:
    """用户代码按模块名 main 注册进 sys.modules，测试完拿掉。"""
    yield
    sys.modules.pop("main", None)


@pytest.fixture
async def docker() -> AsyncIterator[aiodocker.Docker]:
    client = aiodocker.Docker()
    try:
        yield client
    finally:
        await client.close()


@pytest.fixture(params=[RUNC, pytest.param(RUNSC, marks=pytest.mark.gvisor)])
async def sandbox(
    request: pytest.FixtureRequest, docker: aiodocker.Docker, runtime_image: str
) -> Sandbox:
    runtime: str = request.param
    info = await docker.system.info()
    if runtime not in (info.get("Runtimes") or {}):
        pytest.skip(f"Docker 没有注册运行时 {runtime}")
    return Sandbox(docker=docker, image=runtime_image, runtime=runtime)
