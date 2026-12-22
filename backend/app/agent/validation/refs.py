"""引用、类型与可信校验（docs/design/agent-v1.md 第 2.4–2.7、13.2 节）。

只在结构没有 error 级问题时调用：上游关系要靠结构正确的图来算，名字的格式和重复也已经查过。
每个引用最多报一个问题，依次看：可信（只能引用 sys.* 的模板）、存在、在上游、类型。
引用的位置来自 NODE_SPECS 的 ref_sites、template_sites，问题的 path 就用它们给的 JSON Pointer。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from app.agent.dsl.conditions import Condition, const_matches, operator_applies, right_type
from app.agent.dsl.graph import Graph
from app.agent.dsl.nodes import (
    NODE_SPECS,
    AgentNode,
    AnyNode,
    HumanInputField,
    HumanInputNode,
    IfElseNode,
    LlmNode,
    NodeType,
    RefSite,
    TemplateSite,
    VariableAssignerNode,
    VariableAssignment,
)
from app.agent.dsl.nodes.knowledge_retrieval import KNOWLEDGE_RETRIEVAL_OUTPUTS
from app.agent.dsl.scope import ScopeVariable, VarKey, available_variables, graph_variables
from app.agent.dsl.template import template_refs
from app.agent.dsl.types import NS_CONV, NS_SYS, ConstValue, Ref, ValueOrRef, VarType, element_of
from app.agent.enums import AgentKind
from app.agent.validation.ordering import sort_issues
from app.agent.validation.report import Issue, IssueCode, IssueParam, make_issue

__all__ = ["check_refs"]

# 模板里能引用文件以外的任何类型（第 2.4、2.6 节）
_FILE_TYPES = frozenset({VarType.FILE, VarType.ARRAY_FILE})
# 智能体、大模型节点的 context 只能引用上游知识检索节点的这个输出（第 3.2 节）
_RETRIEVAL_RESULT = KNOWLEDGE_RETRIEVAL_OUTPUTS[0].name


@dataclass(frozen=True, slots=True)
class _Lookup:
    """一个节点眼里的变量：visible 是它能引用的，known 是整张图里声明过的。

    retrievals 是图里知识检索节点的 id，查 context 用。
    """

    node_id: str
    visible: Mapping[VarKey, ScopeVariable]
    known: Mapping[VarKey, ScopeVariable]
    retrievals: frozenset[str]

    def problem(self, key: VarKey) -> IssueCode | None:
        if key in self.visible:
            return None
        return IssueCode.REF_NOT_UPSTREAM if key in self.known else IssueCode.REF_NOT_FOUND

    def type_of(self, ref: Ref) -> VarType | None:
        """能引用时的类型；引用本身有问题（另报）或类型推不出来时为 None，不再查类型。"""
        variable = self.visible.get(ref.ref)
        return None if variable is None else variable.type

    def issue(self, code: IssueCode, path: str, **params: IssueParam) -> Issue:
        return make_issue(code, node_id=self.node_id, path=path, params=params)


def check_refs(graph: Graph, kind: AgentKind) -> list[Issue]:
    """只在结构没有 error 级问题时调用：上游关系要靠结构正确的图来算。"""
    known = _index(graph_variables(graph, kind))
    retrievals = frozenset(
        node.id for node in graph.nodes if node.type == NodeType.KNOWLEDGE_RETRIEVAL
    )
    found: list[Issue] = []
    for node in graph.nodes:
        visible = _index(available_variables(graph, kind, node.id))
        found.extend(_node_issues(node, _Lookup(node.id, visible, known, retrievals)))
    return sort_issues(graph, found)


def _index(variables: Iterable[ScopeVariable]) -> dict[VarKey, ScopeVariable]:
    return {variable.key: variable for variable in variables}


def _node_issues(node: AnyNode, lookup: _Lookup) -> list[Issue]:
    spec = NODE_SPECS[node.type]
    found: list[Issue] = []
    for template in spec.template_sites(node.config):
        found.extend(_template_issues(template, lookup))
    for site in spec.ref_sites(node.config):
        found.extend(_ref_site_issues(site, lookup))
    found.extend(_typed_issues(node, lookup))
    return found


# ---------------------------------------------------------------- 模板与引用位置


def _template_issues(site: TemplateSite, lookup: _Lookup) -> list[Issue]:
    found: list[Issue] = []
    for key in template_refs(site.text):
        code = _template_problem(site, key, lookup)
        if code is not None:
            found.append(lookup.issue(code, site.path, ref=f"{key[0]}.{key[1]}"))
    return found


def _template_problem(site: TemplateSite, key: VarKey, lookup: _Lookup) -> IssueCode | None:
    """系统提示词和指令只能引用 sys.*：别的引用一律 REF_UNTRUSTED，不再看存不存在。"""
    if site.sys_only and key[0] != NS_SYS:
        return IssueCode.REF_UNTRUSTED
    problem = lookup.problem(key)
    if problem is not None:
        return problem
    return IssueCode.REF_TYPE_MISMATCH if lookup.visible[key].type in _FILE_TYPES else None


def _ref_site_issues(site: RefSite, lookup: _Lookup) -> list[Issue]:
    code = lookup.problem(site.ref.ref)
    return [] if code is None else [lookup.issue(code, site.path, ref=site.ref.dotted)]


# ---------------------------------------------------------------- 类型


def _typed_issues(node: AnyNode, lookup: _Lookup) -> list[Issue]:
    """按使用处要求的类型查，完全相等才算匹配（第 2.4 节）：资料、条件、变量赋值、表单默认值。

    工具节点参数的类型要按操作的 input_schema 查，在资源校验里拿到定义以后查（tools.py）。
    """
    if isinstance(node, AgentNode | LlmNode):
        return _context_issues(node.config.context, lookup)
    if isinstance(node, IfElseNode):
        found: list[Issue] = []
        for index, case in enumerate(node.config.cases):
            path = f"/config/cases/{index}/condition"
            found.extend(_condition_issues(path, case.condition, lookup))
        return found
    if isinstance(node, VariableAssignerNode):
        return _assignment_issues(node.config.items, lookup)
    if isinstance(node, HumanInputNode):
        return _form_default_issues(node.config.fields, lookup)
    return []


def _form_default_issues(fields: list[HumanInputField], lookup: _Lookup) -> list[Issue]:
    """人工输入字段的默认值引用变量时，类型要和字段的类型相同；常量由取值校验查过。"""
    found: list[Issue] = []
    for index, item in enumerate(fields):
        if isinstance(item.default, Ref):
            path = f"/config/fields/{index}/default"
            found.extend(_expect_ref(item.default, item.type, path, lookup))
    return found


def _context_issues(value: Ref | None, lookup: _Lookup) -> list[Issue]:
    """资料区只放上游知识检索节点的 result（第 3.2 节）。

    别的 array[object]（如智能体节点的 citations）类型虽然一样，内容不是检索结果，同样报
    REF_TYPE_MISMATCH；不存在、不在上游的已在引用位置报过。
    """
    if value is None or value.ref not in lookup.visible:
        return []
    if value.namespace in lookup.retrievals and value.name == _RETRIEVAL_RESULT:
        return []
    return [lookup.issue(IssueCode.REF_TYPE_MISMATCH, "/config/context", ref=value.dotted)]


def _condition_issues(path: str, condition: Condition, lookup: _Lookup) -> list[Issue]:
    """运算符要适用于左边的类型；右边的类型按运算符和左边算（第 2.7 节）。"""
    found: list[Issue] = []
    for index, item in enumerate(condition.items):
        left = None if item.left is None else lookup.type_of(item.left)
        if left is None or item.op is None:
            continue
        base = f"{path}/items/{index}"
        if not operator_applies(item.op, left):
            params = {"op": item.op.value, "type": left.value}
            found.append(lookup.issue(IssueCode.OP_TYPE_MISMATCH, f"{base}/op", **params))
            continue
        expected = right_type(item.op, left)
        if expected is not None:
            found.extend(_expect_value(item.right, expected, f"{base}/right", lookup))
    return found


def _assignment_issues(items: list[VariableAssignment], lookup: _Lookup) -> list[Issue]:
    """variable 是会话变量名，相当于引用 conv.<名字>；append 只用于数组，值是元素类型。"""
    found: list[Issue] = []
    for index, item in enumerate(items):
        if not item.variable:
            continue
        base = f"/config/items/{index}"
        target = lookup.visible.get((NS_CONV, item.variable))
        if target is None:
            ref = f"{NS_CONV}.{item.variable}"
            found.append(lookup.issue(IssueCode.REF_NOT_FOUND, f"{base}/variable", ref=ref))
            continue
        found.extend(_assignment_value(item, target, base, lookup))
    return found


def _assignment_value(
    item: VariableAssignment, target: ScopeVariable, base: str, lookup: _Lookup
) -> list[Issue]:
    if item.op == "clear" or target.type is None:
        return []
    expected = target.type if item.op == "set" else element_of(target.type)
    if expected is None:
        params = {"op": item.op, "type": target.type.value}
        return [lookup.issue(IssueCode.OP_TYPE_MISMATCH, f"{base}/op", **params)]
    return _expect_value(item.value, expected, f"{base}/value", lookup)


def _expect_value(
    value: ValueOrRef | None, expected: VarType, path: str, lookup: _Lookup
) -> list[Issue]:
    """引用按类型比较；常量不符合类型报 FIELD_INVALID。没填的由取值校验报过了。"""
    if isinstance(value, Ref):
        return _expect_ref(value, expected, path, lookup)
    if isinstance(value, ConstValue) and not const_matches(value.value, expected):
        return [lookup.issue(IssueCode.FIELD_INVALID, path)]
    return []


def _expect_ref(value: Ref | None, expected: VarType, path: str, lookup: _Lookup) -> list[Issue]:
    if value is None:
        return []
    actual = lookup.type_of(value)
    if actual is None or actual == expected:
        return []
    params = {"ref": value.dotted, "expected": expected.value, "actual": actual.value}
    return [lookup.issue(IssueCode.REF_TYPE_MISMATCH, path, **params)]
