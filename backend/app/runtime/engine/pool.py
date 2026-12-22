"""变量池（docs/design/agent-v1.md 第 14.3 节）。

- 键是（命名空间, 名字），命名空间是 sys、conv、start 或节点 id；容器变量的命名空间是容器 id。
- 值按 JSON 存：写入时序列化一次，既算大小，也把元组、模型这类非 JSON 的值挡在外面，
  池里存的是解析回来的副本，执行器事后改自己的对象不影响池。
- 暂停时整个池要存进 run.state（M2.3），所以单值和总量都有上限；超了节点失败（OUTPUT_INVALID），
  再按节点的错误策略处理（engine/policy.py）。
- 所有类型都可以是 null：被跳过的节点输出全是 null，参数提取没提取到的也是 null。
- 容器的一轮（M2.4，第 28.5 节）用 RoundPool：主图池上的一层，内部节点的输出和容器变量只写这一层，
  这一轮结束就丢掉；会话变量照旧写主图的池。
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any

from app.agent.dsl import NS_CONV, OutputDecl, VarType, element_of
from app.runtime.engine.context import NodeExecutionError
from app.runtime.enums import RunErrorCode

__all__ = [
    "POOL_MAX_BYTES",
    "VALUE_MAX_BYTES",
    "RoundPool",
    "VariablePool",
    "encode_json",
    "is_number",
    "value_matches",
]

VALUE_MAX_BYTES = 1024 * 1024
POOL_MAX_BYTES = 8 * 1024 * 1024
# 文件类型的值至少有这几个键（第 2.4 节）
FILE_KEYS = frozenset({"id", "name", "mime_type", "size"})

Key = tuple[str, str]


def encode_json(value: Any) -> str:
    """紧凑 JSON，不转义中文；NaN、无穷大和非 JSON 的值抛 ValueError、TypeError。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def is_number(value: Any) -> bool:
    """JSON 数字：布尔不算，浮点数要有限。"""
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))


def _is_file(value: Any) -> bool:
    return isinstance(value, dict) and value.keys() >= FILE_KEYS


_SCALAR_CHECKS: Mapping[VarType, Callable[[Any], bool]] = MappingProxyType(
    {
        VarType.STRING: lambda value: isinstance(value, str),
        VarType.NUMBER: is_number,
        VarType.BOOLEAN: lambda value: isinstance(value, bool),
        VarType.OBJECT: lambda value: isinstance(value, dict),
        VarType.FILE: _is_file,
    }
)


def value_matches(value: Any, var_type: VarType) -> bool:
    """值和声明的类型是否一致（第 2.4 节，按完全相等）。null 总是一致；数组里不能有 null。"""
    if value is None:
        return True
    element = element_of(var_type)
    if element is None:
        return _SCALAR_CHECKS[var_type](value)
    check = _SCALAR_CHECKS[element]
    return isinstance(value, list | tuple) and all(
        item is not None and check(item) for item in value
    )


def _invalid(message: str) -> NodeExecutionError:
    return NodeExecutionError(RunErrorCode.OUTPUT_INVALID, message)


class VariablePool:
    """一次运行的变量池。读不到的变量是 None：没跑到的节点、被跳过的节点都一样。"""

    __slots__ = ("_sizes", "_total", "_values")

    def __init__(self) -> None:
        self._values: dict[str, dict[str, Any]] = {}
        self._sizes: dict[Key, int] = {}
        self._total = 0

    @property
    def total_bytes(self) -> int:
        return self._total

    def get(self, namespace: str, name: str) -> Any:
        return self._values.get(namespace, {}).get(name)

    def has(self, namespace: str, name: str) -> bool:
        return name in self._values.get(namespace, {})

    def namespace(self, namespace: str) -> dict[str, Any]:
        """一个命名空间里的全部值（浅拷贝）。"""
        return dict(self._values.get(namespace, {}))

    def put(self, namespace: str, name: str, value: Any) -> None:
        """写一个值；超过单值或总量上限抛 NodeExecutionError(OUTPUT_INVALID)。"""
        self._commit(namespace, self._stage(namespace, {name: value}))

    def write_outputs(
        self, node_id: str, outputs: Mapping[str, Any], decls: Sequence[OutputDecl]
    ) -> dict[str, Any]:
        """节点成功后一次性写入全部输出：先按声明检查，有一项不符就一项都不写。

        声明了但没给的输出记为 None；给了没声明的算执行器的错，同样报 OUTPUT_INVALID。
        返回写进池里的值。
        """
        declared = {decl.name: decl.type for decl in decls}
        unknown = sorted(set(outputs) - declared.keys())
        if unknown:
            raise _invalid(f"节点给出了没有声明的输出：{', '.join(unknown)}")
        values = {name: outputs.get(name) for name in declared}
        for name, var_type in declared.items():
            if var_type is not None and not value_matches(values[name], var_type):
                raise _invalid(f"输出 {name} 的类型应为 {var_type.value}")
        staged = self._stage(node_id, values)
        self._commit(node_id, staged)
        return {name: value for name, (value, _size) in staged.items()}

    def write_skipped(self, node_id: str, decls: Sequence[OutputDecl]) -> None:
        """被跳过的节点：输出全部为 null（第 2.5 节）。"""
        self._commit(node_id, self._stage(node_id, dict.fromkeys(decl.name for decl in decls)))

    def to_state(self) -> dict[str, dict[str, Any]]:
        """序列化成 run.state 里存的结构：{命名空间: {名字: 值}}。"""
        return {namespace: dict(values) for namespace, values in self._values.items()}

    @classmethod
    def from_state(cls, data: Mapping[str, Mapping[str, Any]]) -> VariablePool:
        """从 run.state 恢复；上限照样检查，存进去的时候没超，读回来也不会超。"""
        pool = cls()
        for namespace, values in data.items():
            pool._commit(namespace, pool._stage(namespace, values))
        return pool

    def _stage(self, namespace: str, values: Mapping[str, Any]) -> dict[str, tuple[Any, int]]:
        """序列化并检查上限，不改池；返回 {名字: (解析回来的值, 字节数)}。"""
        staged: dict[str, tuple[Any, int]] = {}
        total = self._total
        for name, value in values.items():
            try:
                text = encode_json(value)
            except (TypeError, ValueError):
                raise _invalid(f"输出 {name} 不是合法的 JSON 值") from None
            size = len(text.encode("utf-8"))
            if size > VALUE_MAX_BYTES:
                raise _invalid(f"变量 {namespace}.{name} 超过 {VALUE_MAX_BYTES} 字节")
            total += size - self._sizes.get((namespace, name), 0)
            staged[name] = (json.loads(text), size)
        if total > POOL_MAX_BYTES:
            raise _invalid(f"变量池超过 {POOL_MAX_BYTES} 字节")
        return staged

    def _commit(self, namespace: str, staged: Mapping[str, tuple[Any, int]]) -> None:
        bucket = self._values.setdefault(namespace, {})
        for name, (value, size) in staged.items():
            key = (namespace, name)
            self._total += size - self._sizes.get(key, 0)
            self._sizes[key] = size
            bucket[name] = value


class RoundPool(VariablePool):
    """容器一轮的变量池：主图池上的一层（第 28.5 节）。

    读：这一层有这个命名空间（这一轮写过的内部节点、容器变量）就读这一层，否则读主图的池；
    写：都进这一层，只有会话变量照旧写主图的池。单值、总量的上限按这一层自己算；
    这一层不存进 run.state。
    """

    __slots__ = ("_base",)

    def __init__(
        self, base: VariablePool, seeded: Mapping[str, Mapping[str, Any]] | None = None
    ) -> None:
        """seeded 是一开始就放进这一层的值：{命名空间: {名字: 值}}，如容器变量。"""
        super().__init__()
        self._base = base
        for namespace, values in (seeded or {}).items():
            self._commit(namespace, self._stage(namespace, values))

    def get(self, namespace: str, name: str) -> Any:
        if namespace in self._values:
            return super().get(namespace, name)
        return self._base.get(namespace, name)

    def has(self, namespace: str, name: str) -> bool:
        if namespace in self._values:
            return super().has(namespace, name)
        return self._base.has(namespace, name)

    def namespace(self, namespace: str) -> dict[str, Any]:
        if namespace in self._values:
            return super().namespace(namespace)
        return self._base.namespace(namespace)

    def put(self, namespace: str, name: str, value: Any) -> None:
        if namespace == NS_CONV:
            self._base.put(namespace, name, value)
            return
        super().put(namespace, name, value)
