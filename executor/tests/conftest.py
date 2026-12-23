"""executor 测试的三类标记（docs/design/executor-v1.md 第 12 节）。

- 不带标记：纯逻辑，用 fake 驱动，在哪都能跑；
- linux：要 Linux 内核的能力（rlimit、seccomp、prctl），不要 Docker，别的系统上自动跳过；
- sandbox：要 Docker 和运行镜像，runc 也行。默认不跑，用 -m sandbox 选上；
  镜像由 EXECUTOR_TEST_RUNTIME_IMAGE 给，没给就跳过；
- gvisor：要 runsc，默认不跑，CI 的沙箱 job 跑。
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator

import pytest

RUNTIME_IMAGE_ENV = "EXECUTOR_TEST_RUNTIME_IMAGE"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if sys.platform == "linux":
        return
    skip = pytest.mark.skip(reason="要 Linux")
    for item in items:
        if "linux" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def runtime_image() -> str:
    """sandbox 测试用的运行镜像；没给就跳过。"""
    image = os.environ.get(RUNTIME_IMAGE_ENV, "")
    if not image:
        pytest.skip(f"没有设置 {RUNTIME_IMAGE_ENV}")
    return image


@pytest.fixture(autouse=True)
def _drop_stray_log_handlers() -> Iterator[None]:
    """lifespan 里的 configure_logging 会往根日志器装一个写 stdout 的处理器；测完拿掉，恢复级别。"""
    root = logging.getLogger()
    before, level = set(root.handlers), root.level
    yield
    for handler in root.handlers[:]:
        if handler not in before and type(handler) is logging.StreamHandler:
            root.removeHandler(handler)
    root.setLevel(level)
