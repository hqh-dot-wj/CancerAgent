"""运行时复查的问题码 → 运行错误码（agent-v1.md 第 13.4 节，toolhub-v1.md 第 8.3、11 节）。

- 删除、移除、吊销、失去权限：REPUBLISH_REQUIRED；
- 模型停用：MODEL_UNAVAILABLE；工具停用、操作待复核、绑定缺凭据：TOOL_UNAVAILABLE；
- 地址不再被出网策略允许：HTTP_TARGET_NOT_ALLOWED；
- HTTP 请求节点的凭据被删：REPUBLISH_REQUIRED；智能体节点的操作被搭建者去掉：不算失败；
- 子流程、智能体工具调用的智能体没了、发布人失去 use，或锁定的版本找不到：REPUBLISH_REQUIRED；
- warning 不影响运行；几项同时不通过时报处理最重的那一类，message 写明是哪个资源。
"""

from __future__ import annotations

import pytest

from app.agent.dsl import default_graph
from app.agent.dsl.simple import SIMPLE_AGENT_ID
from app.agent.enums import AgentKind
from app.agent.validation.report import IssueCode, IssueLevel, make_issue
from app.runtime.access import HTTP_REQUEST_NODE, run_error_for, snapshot_access_error
from app.runtime.enums import RunErrorCode
from tests.helpers.agent_seed import make_snapshot

pytestmark = pytest.mark.unit

AGENT_NODE = {SIMPLE_AGENT_ID: "agent", "fetch": HTTP_REQUEST_NODE}
SNAPSHOT = make_snapshot(default_graph(AgentKind.CHAT), published_by="u_publisher")


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (IssueCode.MODEL_NOT_FOUND, RunErrorCode.REPUBLISH_REQUIRED),
        (IssueCode.MODEL_NOT_USABLE, RunErrorCode.REPUBLISH_REQUIRED),
        (IssueCode.MODEL_CAPABILITY_MISSING, RunErrorCode.REPUBLISH_REQUIRED),
        (IssueCode.MODEL_DISABLED, RunErrorCode.MODEL_UNAVAILABLE),
        (IssueCode.KB_NOT_FOUND, RunErrorCode.REPUBLISH_REQUIRED),
        (IssueCode.KB_NOT_USABLE, RunErrorCode.REPUBLISH_REQUIRED),
        (IssueCode.TOOL_DISABLED, RunErrorCode.TOOL_UNAVAILABLE),
        (IssueCode.TOOL_OPERATION_PENDING_REVIEW, RunErrorCode.TOOL_UNAVAILABLE),
        (IssueCode.TOOL_REVOKED, RunErrorCode.REPUBLISH_REQUIRED),
        (IssueCode.TOOL_OPERATION_REMOVED, RunErrorCode.REPUBLISH_REQUIRED),
        (IssueCode.TOOL_BINDING_NOT_FOUND, RunErrorCode.REPUBLISH_REQUIRED),
        (IssueCode.TOOL_NOT_USABLE, RunErrorCode.REPUBLISH_REQUIRED),
        (IssueCode.SUBFLOW_NOT_FOUND, RunErrorCode.REPUBLISH_REQUIRED),
        (IssueCode.SUBFLOW_NOT_USABLE, RunErrorCode.REPUBLISH_REQUIRED),
        (IssueCode.HTTP_TARGET_NOT_ALLOWED, RunErrorCode.HTTP_TARGET_NOT_ALLOWED),
    ],
)
def test_issue_codes_map_to_run_errors(code: IssueCode, expected: RunErrorCode) -> None:
    assert run_error_for(make_issue(code), AGENT_NODE) == expected


def test_credentials_depend_on_where_they_are_used() -> None:
    on_binding = make_issue(IssueCode.CREDENTIAL_NOT_FOUND, node_id=SIMPLE_AGENT_ID)
    on_http = make_issue(IssueCode.CREDENTIAL_NOT_FOUND, node_id="fetch")
    assert run_error_for(on_binding, AGENT_NODE) == RunErrorCode.TOOL_UNAVAILABLE
    assert run_error_for(on_http, AGENT_NODE) == RunErrorCode.REPUBLISH_REQUIRED


def test_removed_operation_of_agent_node_and_warnings_do_not_fail_the_run() -> None:
    removed = make_issue(IssueCode.TOOL_OPERATION_NOT_FOUND, node_id=SIMPLE_AGENT_ID)
    assert run_error_for(removed, AGENT_NODE) is None
    elsewhere = make_issue(IssueCode.TOOL_OPERATION_NOT_FOUND, node_id="fetch")
    assert run_error_for(elsewhere, AGENT_NODE) == RunErrorCode.REPUBLISH_REQUIRED
    warning = make_issue(IssueCode.MODEL_DISABLED, level=IssueLevel.WARNING)
    assert run_error_for(warning, AGENT_NODE) is None


def test_no_issue_means_the_run_may_start() -> None:
    assert snapshot_access_error([], SNAPSHOT) is None
    assert snapshot_access_error([make_issue(IssueCode.SECRET_IN_DSL)], SNAPSHOT) is None


def test_heaviest_problem_wins_and_message_names_the_resource() -> None:
    issues = [
        make_issue(IssueCode.MODEL_DISABLED, params={"model": "mdl_chat"}),
        make_issue(IssueCode.TOOL_DISABLED, params={"tool": "天气"}),
        make_issue(IssueCode.KB_NOT_USABLE, params={"kb_id": "kb_manual"}),
    ]
    error = snapshot_access_error(issues, SNAPSHOT)
    assert error is not None
    assert error.code == RunErrorCode.REPUBLISH_REQUIRED
    assert "kb_manual" in error.message
    assert "另有 2 项" in error.message
    recoverable = snapshot_access_error(issues[:2], SNAPSHOT)
    assert recoverable is not None
    assert recoverable.code == RunErrorCode.TOOL_UNAVAILABLE
    only_model = snapshot_access_error(issues[:1], SNAPSHOT)
    assert only_model is not None
    assert only_model.code == RunErrorCode.MODEL_UNAVAILABLE
    assert "mdl_chat" in only_model.message


def test_subflow_problems_name_the_agent_or_version() -> None:
    gone = make_issue(IssueCode.SUBFLOW_NOT_USABLE, params={"agent_id": "agt-weekly"})
    error = snapshot_access_error([gone], SNAPSHOT)
    assert error is not None
    assert error.code == RunErrorCode.REPUBLISH_REQUIRED
    assert "智能体 agt-weekly" in error.message
    version = make_issue(
        IssueCode.SUBFLOW_NOT_FOUND, node_id=SIMPLE_AGENT_ID, params={"version_id": "ver-1"}
    )
    missing = snapshot_access_error([version], SNAPSHOT)
    assert missing is not None
    assert missing.code == RunErrorCode.REPUBLISH_REQUIRED
    assert f"节点 {SIMPLE_AGENT_ID}，版本 ver-1" in missing.message
