"""运行环境清单（docs/design/store-v1.md 8.3）：运行镜像里预装了哪些发行版、各是什么版本。

镜像构建时生成 /opt/agentplatform/runtime.json（images/python313/runtime_manifest.py）。
executor 启动自检时读出来，经 GET /v1/runtimes 给平台；平台和仓库按它检查包的 runtime.requires。
一个 executor 只有一个运行镜像，所以只有一个运行环境，请求里 runtime 为空时用的就是它。
读出来的内容按下面的写法严格检查，不对就当镜像不可用：名字写得不规范的话，依赖检查会悄悄对不上。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from app.generated.executor.v1 import executor_pb2
from app.jsonsafe import loads_strict
from app.sandbox.driver import DriverError, SandboxDriver

RUNTIME_FILE = "/opt/agentplatform/runtime.json"
MANIFEST_KEYS = frozenset({"name", "python_version", "distributions"})
DISTRIBUTION_KEYS = frozenset({"name", "version"})
PYTHON_VERSION_PATTERN = re.compile(r"(3\.\d{1,2})\.\d{1,3}")
DISTRIBUTION_NAME_PATTERN = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")  # PEP 503 的规范写法
VERSION_PATTERN = re.compile(r"[0-9][0-9A-Za-z.!+_-]{0,99}")


class ManifestError(Exception):
    """运行环境清单读不出来或者写法不对。"""


@dataclass(frozen=True, slots=True)
class Distribution:
    name: str
    version: str


@dataclass(frozen=True, slots=True)
class RuntimeManifest:
    name: str  # 如 python-3.13
    python_version: str
    distributions: tuple[Distribution, ...]  # 按名字排序

    def message(self) -> executor_pb2.Runtime:
        return executor_pb2.Runtime(
            name=self.name,
            python_version=self.python_version,
            distributions=[
                executor_pb2.Distribution(name=item.name, version=item.version)
                for item in self.distributions
            ],
        )


def _matched(value: object, pattern: re.Pattern[str], what: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ManifestError(f"{what} 的写法不对")
    return value


def _distribution(value: object) -> Distribution:
    if not isinstance(value, dict) or set(value) != DISTRIBUTION_KEYS:
        raise ManifestError("distributions 里每项要正好有 name 和 version")
    return Distribution(
        name=_matched(value["name"], DISTRIBUTION_NAME_PATTERN, "发行版的名字"),
        version=_matched(value["version"], VERSION_PATTERN, "发行版的版本"),
    )


def parse_manifest(raw: bytes) -> RuntimeManifest:
    """解析 runtime.json；写法不对抛 ManifestError。"""
    try:
        data = loads_strict(raw)
    except ValueError:
        raise ManifestError("不是合法的 JSON") from None
    if not isinstance(data, dict) or set(data) != MANIFEST_KEYS:
        raise ManifestError("要正好有 name、python_version、distributions 三项")
    version = _matched(data["python_version"], PYTHON_VERSION_PATTERN, "python_version")
    minor = version.rpartition(".")[0]
    if data["name"] != f"python-{minor}":
        raise ManifestError("name 和 python_version 对不上")
    items = data["distributions"]
    if not isinstance(items, list):
        raise ManifestError("distributions 要是数组")
    distributions = tuple(_distribution(item) for item in items)
    names = [item.name for item in distributions]
    if names != sorted(set(names)):
        raise ManifestError("distributions 要按名字排序、不重复")
    return RuntimeManifest(
        name=f"python-{minor}", python_version=version, distributions=distributions
    )


async def read_runtime(
    driver: SandboxDriver, image: str, labels: Mapping[str, str]
) -> RuntimeManifest:
    """从运行镜像里读出运行环境清单；读不出来、写法不对都抛 ManifestError。

    labels 打在读文件用的临时容器上，和沙箱容器一样归清扫管。
    """
    try:
        raw = await driver.read_image_file(image, RUNTIME_FILE, labels)
    except DriverError as exc:
        raise ManifestError(exc.detail) from exc
    return parse_manifest(raw)
