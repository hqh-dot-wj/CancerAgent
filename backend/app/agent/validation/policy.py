"""错误策略的取值（docs/design/agent-v1.md 第 2.8、28.1 节）：结构校验第 7 步的一部分。

不支持错误策略的节点（含迭代、循环）填了错误策略，第 1 步就报 FIELD_INVALID（/error_policy），
M2.4 之前用了重试、默认值、失败分支的报 FEATURE_UNAVAILABLE，都走不到这里。这里查：

- 重试：至少 1 次，间隔至少 100 毫秒；上限写在 schema 里；
- 出错后输出默认值（on_error = default）：default_output 必填，可以是空对象；键要是本节点的
  输出名，不能是 error_code、error_message；值的类型要和输出一致，null 也行。问题分类按默认值
  里的 class_id 走出口：class_id 必填，而且要是某个类别的 id；
- on_error 不是 default 时用不到 default_output，不查。

选失败分支时多出的 error 出口由结构校验查有没有连线，error_code、error_message 由作用域给到
error 出口一侧的下游（scope.py）。
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import JsonValue

from app.agent.dsl.conditions import const_matches
from app.agent.dsl.node_base import FAILURE_OUTPUTS, RetryPolicy
from app.agent.dsl.nodes import NODE_SPECS, AnyNode, QuestionClassifierNode
from app.agent.dsl.types import VarType
from app.agent.enums import AgentKind
from app.agent.validation.common import Found
from app.agent.validation.report import IssueCode

__all__ = ["DEFAULT_OUTPUT_PATH", "RETRY_INTERVAL_MIN_MS", "RETRY_MIN", "policy_values"]

RETRY_MIN = 1
RETRY_INTERVAL_MIN_MS = 100
DEFAULT_OUTPUT_PATH = "/error_policy/default_output"
# 问题分类按这个输出的默认值走出口
_CLASS_ID = "class_id"
_FAILURE_NAMES = frozenset(item.name for item in FAILURE_OUTPUTS)


def policy_values(found: Found, node: AnyNode, kind: AgentKind) -> None:
    policy = node.error_policy
    if policy is None or not NODE_SPECS[node.type].supports_error_policy:
        return
    if policy.retry is not None:
        _retry_values(found, policy.retry)
    if policy.on_error == "default":
        _default_output(found, node, kind, policy.default_output)


def _retry_values(found: Found, retry: RetryPolicy) -> None:
    if retry.max_retries < RETRY_MIN:
        found.report(IssueCode.FIELD_INVALID, "/error_policy/retry/max_retries")
    if retry.interval_ms < RETRY_INTERVAL_MIN_MS:
        found.report(IssueCode.FIELD_INVALID, "/error_policy/retry/interval_ms")


def _default_output(
    found: Found, node: AnyNode, kind: AgentKind, values: Mapping[str, JsonValue] | None
) -> None:
    if values is None:
        found.report(IssueCode.FIELD_REQUIRED, DEFAULT_OUTPUT_PATH)
        return
    outputs: dict[str, VarType | None] = {}
    for item in NODE_SPECS[node.type].outputs(node.config, kind):
        outputs.setdefault(item.name, item.type)
    for name, value in values.items():
        if not _fits(outputs, name, value):
            found.report(IssueCode.FIELD_INVALID, _default_path(name))
    if isinstance(node, QuestionClassifierNode):
        _class_default(found, node, values.get(_CLASS_ID))


def _fits(outputs: Mapping[str, VarType | None], name: str, value: JsonValue) -> bool:
    """键是本节点的输出名（失败分支的两个不算），值符合它的类型；类型推不出来的不查值。"""
    if name in _FAILURE_NAMES or name not in outputs:
        return False
    var_type = outputs[name]
    return var_type is None or const_matches(value, var_type)


def _class_default(found: Found, node: QuestionClassifierNode, value: JsonValue) -> None:
    """不是字符串的已经按类型报过了。"""
    path = _default_path(_CLASS_ID)
    if value is None:
        found.report(IssueCode.FIELD_REQUIRED, path)
    elif isinstance(value, str) and value not in {item.id for item in node.config.classes}:
        found.report(IssueCode.FIELD_INVALID, path)


def _default_path(name: str) -> str:
    """输出名放进 JSON Pointer 要转义（RFC 6901）：先 ~ 再 /。"""
    return f"{DEFAULT_OUTPUT_PATH}/{name.replace('~', '~0').replace('/', '~1')}"
