"""引用、类型与可信校验（docs/design/agent-v1.md 第 2.4–2.7、13.2 节）。

只在结构没有 error 级问题时调用：上游关系要靠结构正确的图来算，名字的格式和重复也已经查过。
每个引用最多报一个问题，依次看：可信（只能引用 sys.* 的模板）、存在、在上游、类型。
引用的位置来自 NODE_SPECS 的 ref_sites、template_sites，问题的 path 就用它们给的 JSON Pointer。

容器的 body_ref_sites（迭代的 output，循环的更新和结束条件）按每轮跑完时的作用域查
（scope.body_variables）：能引用容器内的全部节点和容器变量（第 28.1 节）。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from app.agent.dsl.conditions import Condition, const_matches, operator_applies, right_type
from app.agent.dsl.graph import Graph
from app.agent.dsl.nodes import (
    NODE_SPECS,
    AgentConfig,
    AggregatorConfig,
    AggregatorGroup,
    AnyNode,
    HumanInputConfig,
    IfElseConfig,
    IterationConfig,
    LlmConfig,
    LoopConfig,
    NodeType,
    RefSite,
    SkillConfig,
    TemplateSite,
    VariableAssignerConfig,
    VariableAssignment,
)
from app.agent.dsl.nodes.knowledge_retrieval import KNOWLEDGE_RETRIEVAL_OUTPUTS
from app.agent.dsl.nodes.skill import SKILL_FILES_PATH
from app.agent.dsl.scope import GraphScope, ScopeVariable, VarKey
from app.agent.dsl.template import template_refs
from app.agent.dsl.types import (
    NS_CONV,
    NS_SYS,
    ConstValue,
    Ref,
    ValueOrRef,
    VarType,
    array_of,
    element_of,
)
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


@dataclass(frozen=True, slots=True)
class _Views:
    """own 是节点自己眼里的变量；body 是容器每轮跑完时取值处眼里的，不是容器的节点就是 own。"""

    own: _Lookup
    body: _Lookup


def check_refs(graph: Graph, kind: AgentKind) -> list[Issue]:
    """只在结构没有 error 级问题时调用：上游关系要靠结构正确的图来算。"""
    scope = GraphScope(graph, kind)
    known = _index(scope.declared())
    retrievals = frozenset(
        node.id for node in graph.nodes if node.type == NodeType.KNOWLEDGE_RETRIEVAL
    )
    found: list[Issue] = []
    for node in graph.nodes:
        own = _Lookup(node.id, _index(scope.available(node.id)), known, retrievals)
        body = own
        if NODE_SPECS[node.type].body_ref_sites is not None:
            body = _Lookup(node.id, _index(scope.body(node.id)), known, retrievals)
        found.extend(_node_issues(node, _Views(own, body)))
    return sort_issues(graph, found)


def _index(variables: Iterable[ScopeVariable]) -> dict[VarKey, ScopeVariable]:
    return {variable.key: variable for variable in variables}


def _node_issues(node: AnyNode, views: _Views) -> list[Issue]:
    spec = NODE_SPECS[node.type]
    found: list[Issue] = []
    for template in spec.template_sites(node.config):
        found.extend(_template_issues(template, views.own))
    for site in spec.ref_sites(node.config):
        found.extend(_ref_site_issues(site, views.own))
    body_sites = () if spec.body_ref_sites is None else spec.body_ref_sites(node.config)
    for site in body_sites:
        found.extend(_ref_site_issues(site, views.body))
    typed = _TYPED_CHECKS.get(node.type)
    if typed is not None:
        found.extend(typed(node.config, views))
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


# 按使用处要求的类型查，完全相等才算匹配（第 2.4 节）：资料、条件、变量赋值、表单默认值，
# 以及迭代、循环、聚合（第 28.1 节）。引用本身有问题的已在引用位置报过，类型推不出来的不查。
# 工具节点参数的类型要按操作的 input_schema 查，在资源校验里拿到定义以后查（tools.py）。


def _form_default_issues(config: HumanInputConfig, views: _Views) -> list[Issue]:
    """人工输入字段的默认值引用变量时，类型要和字段的类型相同；常量由取值校验查过。"""
    found: list[Issue] = []
    for index, item in enumerate(config.fields):
        if isinstance(item.default, Ref):
            path = f"/config/fields/{index}/default"
            found.extend(_expect_ref(item.default, item.type, path, views.own))
    return found


def _context_issues(config: AgentConfig | LlmConfig, views: _Views) -> list[Issue]:
    """资料区只放上游知识检索节点的 result（第 3.2 节）。

    别的 array[object]（如智能体节点的 citations）类型虽然一样，内容不是检索结果，同样报
    REF_TYPE_MISMATCH；不存在、不在上游的已在引用位置报过。
    """
    value, lookup = config.context, views.own
    if value is None or value.ref not in lookup.visible:
        return []
    if value.namespace in lookup.retrievals and value.name == _RETRIEVAL_RESULT:
        return []
    return [lookup.issue(IssueCode.REF_TYPE_MISMATCH, "/config/context", ref=value.dotted)]


def _skill_file_issues(config: SkillConfig, views: _Views) -> list[Issue]:
    """输入文件只能引用 file 或 array[file]（store-v1.md 11.1）。"""
    actual = None if config.files is None else views.own.type_of(config.files)
    if config.files is None or actual is None or actual in _FILE_TYPES:
        return []
    return [_mismatch(views.own, SKILL_FILES_PATH, config.files)]


def _case_issues(config: IfElseConfig, views: _Views) -> list[Issue]:
    found: list[Issue] = []
    for index, case in enumerate(config.cases):
        path = f"/config/cases/{index}/condition"
        found.extend(_condition_issues(path, case.condition, views.own))
    return found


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


def _assignment_issues(config: VariableAssignerConfig, views: _Views) -> list[Issue]:
    """variable 是会话变量名，相当于引用 conv.<名字>；append 只用于数组，值是元素类型。"""
    found: list[Issue] = []
    lookup = views.own
    for index, item in enumerate(config.items):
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


# ---------------------------------------------------------------- 迭代、循环、聚合


def _iteration_issues(config: IterationConfig, views: _Views) -> list[Issue]:
    """items 要是数组；收集的不能是数组，不然 output 推不出类型（第 28.1 节）。"""
    found: list[Issue] = []
    items = None if config.items is None else views.own.type_of(config.items)
    if config.items is not None and items is not None and element_of(items) is None:
        found.append(_mismatch(views.own, "/config/items", config.items))
    collected = None if config.output is None else views.body.type_of(config.output)
    if config.output is not None and collected is not None and array_of(collected) is None:
        found.append(_mismatch(views.body, "/config/output", config.output))
    return found


def _loop_issues(config: LoopConfig, views: _Views) -> list[Issue]:
    """引用的初值、每轮的更新要和循环变量同类型；结束条件同条件分支，按每轮跑完时的作用域查。"""
    types: dict[str, VarType] = {}
    found: list[Issue] = []
    for index, item in enumerate(config.variables):
        types.setdefault(item.name, item.type)
        if isinstance(item.initial, Ref):
            path = f"/config/variables/{index}/initial"
            found.extend(_expect_ref(item.initial, item.type, path, views.own))
    for index, update in enumerate(config.updates):
        expected = types.get(update.variable)
        if expected is not None:
            path = f"/config/updates/{index}/value"
            found.extend(_expect_ref(update.value, expected, path, views.body))
    if config.break_condition is not None:
        path = "/config/break_condition"
        found.extend(_condition_issues(path, config.break_condition, views.body))
    return found


def _aggregator_issues(config: AggregatorConfig, views: _Views) -> list[Issue]:
    found: list[Issue] = []
    for index, group in enumerate(config.groups):
        found.extend(_group_issues(f"/config/groups/{index}/refs", group, views.own))
    return found


def _group_issues(base: str, group: AggregatorGroup, lookup: _Lookup) -> list[Issue]:
    """同一组的引用类型都要和第一个一样；all 收集成数组，不能收数组（第 28.1 节）。"""
    first = lookup.type_of(group.refs[0]) if group.refs else None
    found: list[Issue] = []
    for index, ref in enumerate(group.refs):
        actual = lookup.type_of(ref)
        path = f"{base}/{index}"
        if actual is None:
            continue
        if group.mode == "all" and element_of(actual) is not None:
            found.append(_mismatch(lookup, path, ref))
        elif first is not None and actual != first:
            params = {"ref": ref.dotted, "expected": first.value, "actual": actual.value}
            found.append(lookup.issue(IssueCode.REF_TYPE_MISMATCH, path, **params))
    return found


def _mismatch(lookup: _Lookup, path: str, ref: Ref) -> Issue:
    return lookup.issue(IssueCode.REF_TYPE_MISMATCH, path, ref=ref.dotted)


_TYPED_CHECKS: Mapping[NodeType, Callable[[Any, _Views], list[Issue]]] = MappingProxyType(
    {
        NodeType.AGENT: _context_issues,
        NodeType.LLM: _context_issues,
        NodeType.IF_ELSE: _case_issues,
        NodeType.VARIABLE_ASSIGNER: _assignment_issues,
        NodeType.HUMAN_INPUT: _form_default_issues,
        NodeType.ITERATION: _iteration_issues,
        NodeType.LOOP: _loop_issues,
        NodeType.AGGREGATOR: _aggregator_issues,
        NodeType.SKILL: _skill_file_issues,
    }
)
