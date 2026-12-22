"""推导类型（docs/design/agent-v1.md 第 28.1 节「推导类型」）：scope.py 用，前端是 dsl/scope.ts。

有的输出类型跟着引用走（结束、迭代、聚合），容器给内部节点的变量也一样（迭代的 item）。
它们按规格的 derived_outputs、container_variables 钩子算，钩子拿 type_of(ref) 查引用的类型：

- type_of 按需求值，结果按「节点的输出」「容器变量」两种单位记下来复用；
- 推不出来，或者引用之间绕成了环（图本身不合法），就是 None：正在推的单位又被问到时当作推不出来；
- sys、conv、start 的类型是声明好的，由 scope.py 按同一套规则给进来；节点 id 命名空间先找输出，
  再找容器变量（循环变量两边同名同类型）；选了失败分支的节点，error_code、error_message 是 string；
- 同一个命名空间里重名的只认第一个，同 scope.py。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from app.agent.dsl.node_base import FAILURE_OUTPUTS, OutputDecl, TypeOf
from app.agent.dsl.nodes import NODE_SPECS, AnyNode
from app.agent.dsl.types import NS_START, RESERVED_NODE_IDS, Ref, VarType
from app.agent.enums import AgentKind

__all__ = ["NAMESPACE_IDS", "DerivedTypes", "VarKey", "has_fail_branch"]

VarKey = tuple[str, str]

# 这些 id 是变量的命名空间。普通节点用了它们（结构校验报 FIELD_INVALID）也不进作用域，
# 免得和 sys、conv、start 混在一起
NAMESPACE_IDS = RESERVED_NODE_IDS | {NS_START}
# 推导的两种单位；环按单位判断：迭代的 output 引用自己的 item 不算环
_OUTPUTS = "outputs"
_CONTAINER = "container"

type _Hook = Callable[[Any, TypeOf], tuple[OutputDecl, ...]]


def has_fail_branch(node: AnyNode) -> bool:
    """选了失败分支：多一个 error 出口，那一侧能引用 error_code、error_message（第 2.8 节）。"""
    policy = node.error_policy
    supported = NODE_SPECS[node.type].supports_error_policy
    return supported and policy is not None and policy.on_error == "fail_branch"


class DerivedTypes:
    """一张图的推导类型。实例只在一次查询（或一次校验）里用，图变了要重建。

    fixed 是 sys、conv、start 的变量 → 类型。
    """

    def __init__(
        self,
        nodes: Mapping[str, AnyNode],
        kind: AgentKind,
        fixed: Mapping[VarKey, VarType | None],
    ) -> None:
        self._kind = kind
        self._nodes = nodes
        self._fixed = fixed
        self._memo: dict[tuple[str, str], tuple[OutputDecl, ...]] = {}
        self._pending: set[tuple[str, str]] = set()

    def type_of(self, ref: Ref) -> VarType | None:
        return self.lookup(ref.ref)

    def lookup(self, key: VarKey) -> VarType | None:
        namespace, name = key
        if namespace in NAMESPACE_IDS:
            return self._fixed.get(key)
        node = self._nodes.get(namespace)
        if node is None:
            return None
        if name in self._output_names(node):
            return _type_named(self._typed_outputs(node), name)
        return _type_named(self.container_variables(node), name)

    def outputs(self, node: AnyNode) -> tuple[OutputDecl, ...]:
        """节点的输出，类型跟着引用走的已推导好；不含失败分支的两个输出。"""
        spec = NODE_SPECS[node.type]
        if spec.derived_outputs is None:
            return spec.outputs(node.config, self._kind)
        return self._derive(_OUTPUTS, node, spec.derived_outputs)

    def container_variables(self, node: AnyNode) -> tuple[OutputDecl, ...]:
        """容器给内部节点的变量；不是容器为空。"""
        hook = NODE_SPECS[node.type].container_variables
        return () if hook is None else self._derive(_CONTAINER, node, hook)

    def _output_names(self, node: AnyNode) -> tuple[str, ...]:
        """输出的名字只看配置（outputs），不用推类型：查名字时不会绕进环里。"""
        names = [item.name for item in NODE_SPECS[node.type].outputs(node.config, self._kind)]
        if has_fail_branch(node):
            names.extend(item.name for item in FAILURE_OUTPUTS)
        return tuple(names)

    def _typed_outputs(self, node: AnyNode) -> tuple[OutputDecl, ...]:
        outputs = self.outputs(node)
        return (*outputs, *FAILURE_OUTPUTS) if has_fail_branch(node) else outputs

    def _derive(self, unit: str, node: AnyNode, hook: _Hook) -> tuple[OutputDecl, ...]:
        key = (unit, node.id)
        found = self._memo.get(key)
        if found is not None:
            return found
        if key in self._pending:
            # 引用绕回了正在推的单位：这一圈上的类型都推不出来，也不记下来
            return ()
        self._pending.add(key)
        try:
            found = hook(node.config, self.type_of)
        finally:
            self._pending.discard(key)
        self._memo[key] = found
        return found


def _type_named(decls: tuple[OutputDecl, ...], name: str) -> VarType | None:
    return next((item.type for item in decls if item.name == name), None)
