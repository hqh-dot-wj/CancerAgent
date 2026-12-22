"""迭代、循环、聚合、子流程的取值校验（docs/design/agent-v1.md 第 3.4、28.1 节）。

结构校验第 7 步的一部分（values.py 按节点类型调用）。

只查配置本身：必填、名字、个数、常量的类型。引用的类型（items 要是数组、收集的不能是数组、
初值和更新的值和循环变量一致、同一组的引用类型一样）在引用校验里查（refs.py）。

- 迭代：items、output 必填；
- 循环：循环变量的名字同字段（格式、重复），不能叫 index、iterations；类型不能是文件；
  初值是常量时要符合类型，null 也行。结束条件同条件分支的条件。每条更新的 variable 要是
  声明过的循环变量，value 必填；
- 聚合：至少一组；组名同字段（格式、重复）；每组 2–10 个引用（上限在 schema 里）；
- 子流程：agent_id 必填。目标的输入输出、能不能暂停、在不在、有没有权限在资源校验里查；
  output_fields 同工具节点，名字不在这里查，在资源校验里和目标的输出比对。
"""

from __future__ import annotations

from app.agent.dsl.conditions import const_matches
from app.agent.dsl.nodes import (
    AGGREGATOR_REFS_MIN,
    LOOP_RESERVED_NAMES,
    LOOP_VARIABLE_TYPES,
    AggregatorConfig,
    IterationConfig,
    LoopConfig,
    SubflowConfig,
)
from app.agent.dsl.types import ConstValue
from app.agent.enums import AgentKind
from app.agent.validation.common import (
    Found,
    check_names,
    condition_values,
    require_items,
    require_text,
)
from app.agent.validation.report import IssueCode

__all__ = ["aggregator_values", "iteration_values", "loop_values", "subflow_values"]


def iteration_values(config: IterationConfig, kind: AgentKind, found: Found) -> None:
    if config.items is None:
        found.report(IssueCode.FIELD_REQUIRED, "/config/items")
    if config.output is None:
        found.report(IssueCode.FIELD_REQUIRED, "/config/output")


def loop_values(config: LoopConfig, kind: AgentKind, found: Found) -> None:
    _loop_variables(found, config)
    if config.break_condition is not None:
        condition_values(found, "/config/break_condition", config.break_condition)
    _loop_updates(found, config)


def _loop_variables(found: Found, config: LoopConfig) -> None:
    base = "/config/variables"
    check_names(found, base, [item.name for item in config.variables], LOOP_RESERVED_NAMES)
    for index, item in enumerate(config.variables):
        if item.type not in LOOP_VARIABLE_TYPES:
            found.report(IssueCode.FIELD_INVALID, f"{base}/{index}/type")
        initial = item.initial
        if isinstance(initial, ConstValue) and not const_matches(initial.value, item.type):
            found.report(IssueCode.FIELD_INVALID, f"{base}/{index}/initial")


def _loop_updates(found: Found, config: LoopConfig) -> None:
    declared = {item.name for item in config.variables if item.name}
    for index, update in enumerate(config.updates):
        path = f"/config/updates/{index}"
        if not update.variable:
            found.report(IssueCode.FIELD_REQUIRED, f"{path}/variable")
        elif update.variable not in declared:
            found.report(IssueCode.FIELD_INVALID, f"{path}/variable")
        if update.value is None:
            found.report(IssueCode.FIELD_REQUIRED, f"{path}/value")


def aggregator_values(config: AggregatorConfig, kind: AgentKind, found: Found) -> None:
    base = "/config/groups"
    require_items(found, base, config.groups)
    check_names(found, base, [group.name for group in config.groups])
    for index, group in enumerate(config.groups):
        if len(group.refs) < AGGREGATOR_REFS_MIN:
            code = IssueCode.FIELD_REQUIRED if not group.refs else IssueCode.FIELD_INVALID
            found.report(code, f"{base}/{index}/refs")


def subflow_values(config: SubflowConfig, kind: AgentKind, found: Found) -> None:
    require_text(found, "/config/agent_id", config.agent_id)
