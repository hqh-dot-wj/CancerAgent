"""executor 的运行环境清单（docs/design/store-v1.md 8.3）。装包、升级时按它检查 runtime.requires。

- 取到的缓存 10 分钟；同时来的几个请求只问一次；
- 取不到抛 RuntimeCatalogError，不缓存：下一次再问。清单是空的也算取不到，运行镜像里至少有一个，
  把空清单缓存下来，10 分钟里什么包都装不上。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from packaging.utils import canonicalize_name

from app.core.transport.generated.executor.v1.executor_pb2 import Runtime
from app.toolhub.executor.client import ExecutorCaller
from app.toolhub.executor.errors import ExecutorFailure
from app.toolhub.packages.ports import RuntimeCatalogError, RuntimeEnvironment
from app.toolhub.packages.single_flight import SingleFlight

__all__ = ["CACHE_SECONDS", "ExecutorRuntimes"]

CACHE_SECONDS = 600.0
_CATALOG = "runtimes"


@dataclass(frozen=True, slots=True)
class _Cached:
    environments: tuple[RuntimeEnvironment, ...]
    expires_at: float


def _environment(raw: Runtime) -> RuntimeEnvironment:
    distributions = {str(canonicalize_name(item.name)): item.version for item in raw.distributions}
    return RuntimeEnvironment(raw.name, raw.python_version, distributions)


class ExecutorRuntimes:
    """RuntimeCatalog 的实现。clock 是单调时钟，测试换成假的。"""

    def __init__(
        self, executor: ExecutorCaller, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._executor = executor
        self._clock = clock
        self._cached: _Cached | None = None
        self._asking: SingleFlight[str, tuple[RuntimeEnvironment, ...]] = SingleFlight()

    async def environments(self) -> tuple[RuntimeEnvironment, ...]:
        cached = self._cached
        if cached is not None and self._clock() < cached.expires_at:
            return cached.environments
        return await self._asking.run(_CATALOG, self._ask)

    async def _ask(self) -> tuple[RuntimeEnvironment, ...]:
        reply = await self._executor.list_runtimes()
        if isinstance(reply, ExecutorFailure):
            raise RuntimeCatalogError(f"取不到运行环境（{reply.code.value}）")
        if not reply.runtimes:
            raise RuntimeCatalogError("executor 给的运行环境清单是空的")
        environments = tuple(_environment(item) for item in reply.runtimes)
        self._cached = _Cached(environments, self._clock() + CACHE_SECONDS)
        return environments
