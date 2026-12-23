"""从仓库装的函数包的调用（docs/design/store-v1.md 8.4、第 9 节），归 P2b。

配置、密钥、调 executor、第二道脱敏、校验输出、映射错误和后台编写的函数工具一样，都在
function_calls.FunctionPipeline 里；这里只管取代码：

- 当前版本的行和制品经 package_reading.PackageReader 读，读不出来报 TOOL_UNAVAILABLE，写
  last_call_error。制品 executor 收到以后再核对一遍 sha256；
- 入口、输出 schema 取清单里同名的操作，运行环境取 runtime.base，配置 schema 取 config；
- 出网、内存、超时取这一版的权限摘要（3.6）：清单写的，省略的补过默认值，管理员确认的就是这一份。
  超时是摘要的 timeoutSeconds、工具的 timeout_ms、运行的剩余时间里最小的。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.toolhub.execution.call_effects import AcceptedCall, CallEffects, Stop
from app.toolhub.execution.function_calls import FunctionPipeline, LoadedFunction
from app.toolhub.execution.function_requests import FunctionCode, PackagedCode
from app.toolhub.execution.function_runs import FunctionExecutor
from app.toolhub.execution.package_reading import PackageReader, missing_version
from app.toolhub.execution.reading import ExecutionBase
from app.toolhub.execution.rows import PackageVersionRow
from app.toolhub.packages.manifests import config_schema_of

__all__ = ["PackageFunctionCalls"]

_MS_PER_SECOND = 1000


def _operation(version: PackageVersionRow | None, name: str) -> Mapping[str, Any] | None:
    """清单里的一个操作。"""
    if version is None:
        return None
    return next((item for item in version.manifest["operations"] if item["name"] == name), None)


class PackageFunctionCalls(FunctionPipeline):
    """从仓库装的函数包。"""

    def __init__(
        self,
        base: ExecutionBase,
        *,
        effects: CallEffects,
        executor: FunctionExecutor,
        packages: PackageReader,
    ) -> None:
        super().__init__(base, effects=effects, executor=executor)
        self._packages = packages

    async def _load(self, call: AcceptedCall) -> LoadedFunction | Stop:
        tool = call.tool
        version = await self._packages.version(tool)
        operation = _operation(version, call.definition.name)
        if version is None or operation is None:
            return missing_version(tool)
        archive = await self._packages.archive(
            version.object_key, version.sha256, deadline=call.ctx.deadline
        )
        if isinstance(archive, Stop):
            return archive
        limits = version.permissions["limits"]
        source = PackagedCode(
            archive=archive,
            sha256=version.sha256,
            entry=operation["entry"],
            runtime=version.manifest["runtime"]["base"],
        )
        code = FunctionCode(
            source=source,
            memory_mb=limits["memoryMb"],
            allowed_domains=tuple(version.permissions["network"]),
            output_schema=operation.get("outputSchema"),
        )
        timeout_ms = min(tool.timeout_ms, limits["timeoutSeconds"] * _MS_PER_SECOND)
        return LoadedFunction(code, config_schema_of(version.manifest), timeout_ms)
