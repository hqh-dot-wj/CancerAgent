"""智能体接口错误（docs/design/agent-v1.md 第 9.1 节）：状态码、错误码，GRAPH_INVALID 的 issues。"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent import errors
from app.agent.validation.report import IssueCode, IssueEdge, IssueLevel, make_issue
from app.core.errors import PROBLEM_MEDIA_TYPE, AppError, register_error_handlers

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("build", "status", "code"),
    [
        (errors.agent_not_found, 404, "AGENT_NOT_FOUND"),
        (errors.agent_version_not_found, 404, "AGENT_VERSION_NOT_FOUND"),
        (errors.agent_not_published, 409, "AGENT_NOT_PUBLISHED"),
        (errors.agent_kind_mismatch, 400, "AGENT_KIND_MISMATCH"),
    ],
)
def test_plain_errors(build: Callable[[], AppError], status: int, code: str) -> None:
    exc = build()
    assert (exc.status_code, exc.code) == (status, code)
    assert exc.title
    assert dict(exc.extensions) == {}


def test_dsl_version_unsupported_names_the_version() -> None:
    exc = errors.dsl_version_unsupported(2)
    assert (exc.status_code, exc.code) == (400, "DSL_VERSION_UNSUPPORTED")
    assert exc.detail is not None
    assert "2" in exc.detail
    # 原始 JSON 里不一定是整数
    assert "v9" in str(errors.dsl_version_unsupported("v9").detail)


def test_graph_invalid_carries_issues_as_json() -> None:
    issues = [
        make_issue(IssueCode.REF_UNTRUSTED, node_id="agent", path="/config/system_prompt"),
        make_issue(
            IssueCode.OUTLET_UNCONNECTED,
            node_id="check",
            params={"handle": "else"},
            edge=IssueEdge(source="check", source_handle="else", target="answer"),
        ),
    ]
    exc = errors.graph_invalid(issues)
    assert (exc.status_code, exc.code) == (400, "GRAPH_INVALID")
    assert exc.extensions["issues"] == [issue.model_dump(mode="json") for issue in issues]
    first = exc.extensions["issues"][0]
    assert first["code"] == "REF_UNTRUSTED"
    assert first["level"] == IssueLevel.ERROR.value
    assert exc.extensions["issues"][1]["edge"]["source_handle"] == "else"


def test_graph_invalid_renders_issues_member() -> None:
    issue = make_issue(IssueCode.START_MISSING)
    app = FastAPI()
    register_error_handlers(app)

    @app.post("/_test/publish")
    async def _publish() -> None:
        raise errors.graph_invalid([issue])

    with TestClient(app) as client:
        resp = client.post("/_test/publish")

    assert resp.status_code == 400
    assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = resp.json()
    assert body["code"] == "GRAPH_INVALID"
    assert body["issues"] == [issue.model_dump(mode="json")]
    assert body["issues"][0]["node_id"] is None


def test_graph_invalid_with_no_issues_still_has_member() -> None:
    assert errors.graph_invalid([]).extensions["issues"] == []
