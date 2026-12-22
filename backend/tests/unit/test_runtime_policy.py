"""节点的错误策略：什么时候重试、重试也失败以后怎么兜底（docs/design/agent-v1.md 第 2.8、28.5 节）。

只测 engine/policy.py 的判断；写变量池、记步骤、发事件见 test_runtime_engine_policy.py。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import NODE_SPECS, NodeType
from app.runtime.engine.context import NodeError, PlannedNode
from app.runtime.engine.policy import ERROR_HANDLING_KEY, fallback, is_run_level, retry_delay
from app.runtime.enums import RunErrorCode
from tests.helpers.runtime_fakes import planned

pytestmark = pytest.mark.unit

TIMEOUT = NodeError(RunErrorCode.NODE_TIMEOUT, "模型超时")
REJECTED = NodeError(RunErrorCode.TOOL_REJECTED, "被拒绝")
CLASSES = [{"id": "refund", "name": "退款"}, {"id": "other", "name": "其他"}]


def _node(
    node_type: NodeType,
    policy: dict[str, Any] | None,
    config: dict[str, Any] | None = None,
) -> PlannedNode:
    raw: dict[str, Any] = {"id": "n", "type": node_type.value, "config": config or {}}
    if policy is not None:
        raw["error_policy"] = policy
    return planned(NODE_SPECS[node_type].node_model.model_validate(raw))


def _llm(policy: dict[str, Any] | None) -> PlannedNode:
    return _node(NodeType.LLM, policy)


def _retry(node: PlannedNode, error: NodeError = TIMEOUT, **state: Any) -> float | None:
    values: dict[str, Any] = {"attempt": 1, "paused": False, "delivered": False}
    values.update(state)
    return retry_delay(node, error, **values)


# ---------------------------------------------------------------- 重试


def test_retry_waits_the_interval_until_max_retries() -> None:
    node = _llm({"retry": {"max_retries": 2, "interval_ms": 250}})
    assert _retry(node, attempt=1) == pytest.approx(0.25)
    assert _retry(node, attempt=2) == pytest.approx(0.25)
    # 第 3 次也失败：已经重试了 2 次
    assert _retry(node, attempt=3) is None


def test_retry_needs_a_retryable_code_and_a_retry_policy() -> None:
    node = _llm({"retry": {"max_retries": 3, "interval_ms": 100}})
    assert _retry(node, REJECTED) is None
    assert _retry(_llm({"on_error": "default"})) is None
    assert _retry(_llm(None)) is None


def test_no_retry_after_a_pause_or_once_text_reached_an_answer() -> None:
    node = _llm({"retry": {"max_retries": 3, "interval_ms": 100}})
    assert _retry(node, paused=True) is None
    assert _retry(node, delivered=True) is None


def test_old_drafts_without_lower_bounds_still_work() -> None:
    # M2.1–M2.3 存下的草稿里 retry 可能是 0 次、0 毫秒；负数也不会让它等负的时间
    assert _retry(_llm({"retry": {"max_retries": 0, "interval_ms": 100}})) is None
    assert _retry(_llm({"retry": {"max_retries": 1, "interval_ms": -5}})) == 0


def test_nodes_without_error_policy_support_never_retry() -> None:
    template = _node(NodeType.TEMPLATE, {"retry": {"max_retries": 3, "interval_ms": 100}})
    assert _retry(template) is None
    assert fallback(template, TIMEOUT) is None


# ---------------------------------------------------------------- 兜底


def test_run_level_errors_are_not_for_the_node() -> None:
    node = _llm({"on_error": "fail_branch"})
    for code in (
        RunErrorCode.RUN_TIMEOUT,
        RunErrorCode.NODE_LIMIT_EXCEEDED,
        RunErrorCode.TOKEN_LIMIT_EXCEEDED,
        RunErrorCode.INTERRUPTED,
    ):
        error = NodeError(code, "超了")
        assert is_run_level(error)
        assert fallback(node, error) is None
        assert retry_delay(node, error, attempt=1, paused=False, delivered=False) is None
    assert not is_run_level(TIMEOUT)


def test_terminate_has_no_fallback() -> None:
    assert fallback(_llm({"on_error": "terminate"}), TIMEOUT) is None
    assert fallback(_llm(None), TIMEOUT) is None


def test_default_fills_missing_outputs_with_null_and_goes_out() -> None:
    config = {
        "response_format": {
            "kind": "json",
            "fields": [{"name": "score", "type": "number"}, {"name": "tag", "type": "string"}],
        }
    }
    policy = {"on_error": "default", "default_output": {"text": "暂时答不了", "score": 0}}
    chosen = fallback(_node(NodeType.LLM, policy, config), TIMEOUT)
    assert chosen is not None
    assert chosen.handling == "default"
    assert dict(chosen.outputs) == {"text": "暂时答不了", "score": 0, "tag": None}
    assert chosen.handle == "out"
    assert [decl.name for decl in chosen.decls] == ["text", "score", "tag"]


def test_default_ignores_keys_that_are_not_outputs() -> None:
    policy = {"on_error": "default", "default_output": {"text": "好", "nope": 1}}
    chosen = fallback(_llm(policy), TIMEOUT)
    assert chosen is not None
    assert dict(chosen.outputs) == {"text": "好"}


def test_classifier_default_goes_to_the_class_in_the_default() -> None:
    config = {"model": {"model_or_route": "route_small"}, "classes": CLASSES}
    policy = {"on_error": "default", "default_output": {"class_id": "other", "class_name": "其他"}}
    chosen = fallback(_node(NodeType.QUESTION_CLASSIFIER, policy, config), TIMEOUT)
    assert chosen is not None
    assert chosen.handle == "other"
    # 默认值里的类别不是它的出口（校验本该拦下）：没法兜底，照终止
    wrong = {"on_error": "default", "default_output": {"class_id": "gone"}}
    assert fallback(_node(NodeType.QUESTION_CLASSIFIER, wrong, config), TIMEOUT) is None


def test_fail_branch_gives_the_error_and_null_outputs() -> None:
    chosen = fallback(_llm({"on_error": "fail_branch"}), REJECTED)
    assert chosen is not None
    assert chosen.handling == "fail_branch"
    assert chosen.handle == "error"
    assert dict(chosen.outputs) == {
        "text": None,
        "error_code": "TOOL_REJECTED",
        "error_message": "被拒绝",
    }
    assert [decl.name for decl in chosen.decls] == ["text", "error_code", "error_message"]
    assert ERROR_HANDLING_KEY == "error_handling"
