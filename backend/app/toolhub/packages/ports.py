"""安装、升级和执行包要用的外部依赖（docs/design/store-v1.md 第 6–9 节）。

后台接口从 AdminContext.packages 取；install_toolhub_service 装配后挂在 app.state.toolhub_packages。
测试直接换成假的。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol


class StoreUnreachableError(Exception):
    """连不上仓库、超时、响应不是 200。"""


class NoTrustedIndexError(Exception):
    """平台还没有信任的签名索引：从没同步成功过，或者执行了 store reset-trust、还没重新同步。"""


class TargetInvalidError(Exception):
    """信任的元数据里没有这个目标文件，或者下载的内容和里面的长度、sha256 不符。"""


class RuntimeCatalogError(Exception):
    """从 executor 取不到运行环境。"""


class ArchiveUnavailableError(Exception):
    """对象存储里没有这个制品，或者内容和记下的 sha256 不符。"""


class StoreClient(Protocol):
    async def fetch_target(self, path: str, *, max_bytes: int) -> bytes:
        """下载一个目标文件（TUF 的目标路径，不带哈希前缀），按信任的 targets 元数据校验过才返回。

        连不上抛 StoreUnreachableError；还没有信任的元数据抛 NoTrustedIndexError；元数据里没有它、
        长度或 sha256 不符、超过 max_bytes 抛 TargetInvalidError。元数据有没有过期由调用方判断。
        """
        ...


@dataclass(frozen=True, slots=True)
class RuntimeEnvironment:
    """executor 的一个运行环境。distributions：PEP 503 规范写法的名字 → 版本。"""

    name: str
    python_version: str
    distributions: Mapping[str, str]


class RuntimeCatalog(Protocol):
    async def environments(self) -> tuple[RuntimeEnvironment, ...]:
        """GET /v1/runtimes 的结果，缓存 10 分钟；取不到时抛 RuntimeCatalogError。"""
        ...


class PackageArchives(Protocol):
    """对象存储里的制品，只写一次。"""

    async def save(self, key: str, data: bytes) -> None: ...

    async def read(self, key: str, sha256: str) -> bytes:
        """每次读出来都校验 sha256；进程内按 sha256 缓存，合计最多 64 MiB。

        没有或者不符时抛 ArchiveUnavailableError。
        """
        ...

    async def delete(self, keys: Sequence[str]) -> None: ...


@dataclass(frozen=True, slots=True)
class PackagePorts:
    store: StoreClient | None  # 没启用仓库时为空
    runtimes: RuntimeCatalog
    archives: PackageArchives
