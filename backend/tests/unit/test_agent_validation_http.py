"""HTTP 请求节点的校验（docs/design/agent-v1.md 第 3.3、13.3 节；toolhub-v1.md 5.2、5.4、8.5 节）。

取值（保存草稿时就查，不查库）：

- 地址：协议、主机、端口写死，第一个占位符只在路径或查询串里；协议只能是 http、https；
  不带用户名密码、不带片段，写死的部分没有空白；不满足的报一条 FIELD_INVALID；
- 请求头的名字是 token，不能是 Host、Content-Length 这类由 toolhub 管的头，也不能是 Proxy-*；
  值里写死的部分不能有 CR、LF；Authorization、Cookie、X-Api-Key 这类头写了常量给 warning；
- 查询参数、表单项的名字必填；json 请求体替换占位符后要能解析；选了凭据要填凭据；
- 超时的范围由 schema 管。

引用：地址、查询参数和请求头的值、当前 kind 用到的请求体都是模板。

资源：check_http_target 按地址在第一个占位符之前的部分和凭据查，(前缀, 凭据) 相同的只查一次，
保存草稿时也查；地址类的问题在 /config/url，凭据类的在 /config/auth/credential_id。
图里没有 HTTP 请求和工具时一次都不调 toolhub。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest
from pydantic import ValidationError

from app.agent.dsl import Graph, LimitBounds
from app.agent.dsl.nodes.http_request import (
    HTTP_TIMEOUT_MAX_MS,
    HTTP_TIMEOUT_MIN_MS,
    HttpRequestConfig,
)
from app.agent.enums import AgentKind
from app.agent.validation import Issue, validate_draft
from app.agent.validation.http import json_template_ok, static_prefix, url_fixed
from app.agent.validation.resources import ResourceChecker
from app.agent.validation.tool_resources import ToolhubUnavailableError
from app.iam.principal import Principal
from app.iam.resources import BoundResources
from app.toolhub.service import (
    BindingIssue,
    HttpCall,
    HttpCallResult,
    OperationDescriptor,
    ToolCallContext,
    ToolCallResult,
)
from tests.helpers.iam_memory_store import InMemoryIamStore

pytestmark = pytest.mark.unit

BOUNDS = LimitBounds.model_validate(
    {
        "max_node_executions": {"default": 100, "max": 200},
        "timeout_seconds": {"default": 300, "max": 600},
        "max_run_tokens": {"default": 200000, "max": 400000},
    }
)
AGENT_ID = "agt_1"
API = "https://api.example.com/v1/"
USER = Principal(
    user_id="u_editor", username="editor", display_name="编辑", permissions=frozenset()
)
# 资源校验不用会话：图里没有模型和知识库
NO_SESSION: Any = object()
START = {"id": "start", "type": "start"}
ANSWER = {"id": "answer", "type": "answer", "config": {"text": "好的"}}


class NoResources:
    """资源校验当作没有问题：取值和引用的用例只看结构和引用。"""

    async def check(self, graph: Graph, *, kind: AgentKind, with_permissions: bool) -> list[Issue]:
        return []


@dataclass
class HttpTargets:
    """只该被问 check_http_target 的 toolhub 替身：按 (前缀, 凭据) 给问题码，记下每次调用。"""

    codes: dict[tuple[str, str | None], str] = field(default_factory=dict)
    calls: list[tuple[str, str | None, str | None]] = field(default_factory=list)

    async def check_http_target(
        self, url: str, *, agent_id: str | None = None, credential_id: str | None = None
    ) -> str | None:
        self.calls.append((url, agent_id, credential_id))
        return self.codes.get((url, credential_id))

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        raise AssertionError("图里没有工具，不该取绑定的描述")

    async def check_bindings(
        self, agent_id: str, refs: Sequence[tuple[str, str | None]], principal: Principal
    ) -> list[BindingIssue]:
        raise AssertionError("图里没有工具，不该查绑定")

    async def call_operation(
        self, binding_id: str, operation: str, arguments: Mapping[str, Any], ctx: ToolCallContext
    ) -> ToolCallResult:
        raise AssertionError("校验不调用工具")

    async def http_request(self, call: HttpCall, ctx: ToolCallContext) -> HttpCallResult:
        raise AssertionError("校验不发请求")


def http(node_id: str = "http", **config: Any) -> dict[str, Any]:
    config.setdefault("url", f"{API}items")
    return {"id": node_id, "type": "http_request", "config": config}


def chain(*nodes: dict[str, Any], tail: tuple[dict[str, Any], ...] = ()) -> Graph:
    """start → nodes… → tail… → answer，每个节点都从 out 出口连到下一个。"""
    ordered = [START, *nodes, *tail, ANSWER]
    edges = [
        {"source": a["id"], "source_handle": "out", "target": b["id"]}
        for a, b in zip(ordered, ordered[1:], strict=False)
    ]
    return Graph.model_validate(
        {"dsl_version": 1, "kind": "chat", "nodes": ordered, "edges": edges}
    )


async def issues_of(graph: Graph) -> list[Issue]:
    return await validate_draft(graph, kind=graph.kind, bounds=BOUNDS, resources=NoResources())


def view(issues: list[Issue]) -> list[tuple[str, str, str | None, str | None]]:
    return [(item.code.value, item.level.value, item.node_id, item.path) for item in issues]


def checker(toolhub: HttpTargets | None) -> ResourceChecker:
    return ResourceChecker(
        NO_SESSION,
        principal=USER,
        grants=InMemoryIamStore(),
        resources=BoundResources({}),
        toolhub=toolhub,
        agent_id=AGENT_ID,
    )


# ---------------------------------------------------------------- 地址、请求体的规则


@pytest.mark.parametrize(
    "url",
    [
        "https://api.example.com",
        "https://api.example.com/",
        "http://api.example.com:8080/v1/items/{{#start.query#}}",
        "https://api.example.com?q={{#start.query#}}",
        "https://api.example.com/{{#start.query#}}?lang={{#sys.user_id#}}",
        "HTTPS://API.EXAMPLE.COM/x",
        "https://10.0.0.8/x",
        "https://[::1]:8443/x",
    ],
)
def test_fixed_urls(url: str) -> None:
    assert url_fixed(url)


@pytest.mark.parametrize(
    "url",
    [
        "api.example.com/x",
        "ftp://files.example.com/x",
        "{{#start.query#}}",
        "https://{{#start.query#}}/v1",
        "https://api.{{#start.query#}}.com/",
        "https://api.example.com{{#start.query#}}",
        "https://api.example.com:{{#start.query#}}/x",
        "https://user:pw@api.example.com/",
        "https://api.example.com/a#top",
        "https://api.example.com/a b",
        " https://api.example.com/",
        "https://:8080/x",
        "https:///x",
        "https://api.example.com:0/",
        "https://api.example.com:99999/",
        "https://api.example.com:abc/",
    ],
)
def test_urls_that_are_not_fixed(url: str) -> None:
    assert not url_fixed(url)


def test_static_prefix_stops_at_the_first_placeholder() -> None:
    assert static_prefix(f"{API}{{{{#start.query#}}}}/x") == API
    assert static_prefix(f"{API}items") == f"{API}items"


@pytest.mark.parametrize(
    "template",
    [
        '{"q": "{{#start.query#}}"}',
        '{"n": {{#start.query#}}}',
        '[{{#start.query#}}, "{{#sys.user_id#}}"]',
        '{"q": "{{#start.query#}}-{{#sys.user_id#}}"}',
        r'{"q": "a\"{{#start.query#}}"}',
        "{{#start.query#}}",
    ],
)
def test_json_templates_that_parse(template: str) -> None:
    assert json_template_ok(template)


@pytest.mark.parametrize(
    "template",
    [
        r'{"q": "\{{#start.query#}}"}',
        '{"a": NaN}',
        '{"a": 1',
        '{"q": "{{#start.query#}}',
        '{"a": {{#start.query#}}{{#sys.user_id#}}}',
    ],
)
def test_json_templates_that_do_not_parse(template: str) -> None:
    assert not json_template_ok(template)


# ---------------------------------------------------------------- 取值


async def test_a_complete_request_has_no_issues() -> None:
    node = http(
        method="POST",
        url=f"{API}items/{{{{#start.query#}}}}",
        query=[{"name": "lang", "value": "zh"}],
        headers=[{"name": "X-Trace", "value": "{{#sys.run_id#}}"}],
        body={"kind": "json", "content": '{"q": "{{#start.query#}}"}'},
        auth={"kind": "credential", "credential_id": "hcred_1"},
    )
    assert await issues_of(chain(node)) == []


async def test_url_is_required_and_fixed() -> None:
    graph = chain(http("a", url=""), http("b", url="https://{{#start.query#}}/v1"))
    assert view(await issues_of(graph)) == [
        ("FIELD_REQUIRED", "error", "a", "/config/url"),
        ("FIELD_INVALID", "error", "b", "/config/url"),
    ]


async def test_header_rules() -> None:
    headers = [
        {"name": "", "value": "x"},
        {"name": "Bad Header", "value": "x"},
        {"name": "Host", "value": "example.com"},
        {"name": "Content-Length", "value": "3"},
        {"name": "Proxy-Authorization", "value": "Basic eA=="},
        {"name": "X-Note", "value": "a\r\nInjected: 1"},
        {"name": "authorization", "value": "Bearer sk-live"},
        {"name": "Authorization", "value": "Bearer {{#start.query#}}"},
        {"name": "Cookie", "value": ""},
        {"name": "X-Api-Key", "value": "k-123"},
    ]
    assert view(await issues_of(chain(http(headers=headers)))) == [
        ("FIELD_REQUIRED", "error", "http", "/config/headers/0/name"),
        ("FIELD_INVALID", "error", "http", "/config/headers/1/name"),
        ("FIELD_INVALID", "error", "http", "/config/headers/2/name"),
        ("FIELD_INVALID", "error", "http", "/config/headers/3/name"),
        # Proxy-* 由 toolhub 管，写了不能保存；值又是常量的密钥，照样提示
        ("FIELD_INVALID", "error", "http", "/config/headers/4/name"),
        ("SECRET_IN_DSL", "warning", "http", "/config/headers/4/value"),
        ("FIELD_INVALID", "error", "http", "/config/headers/5/value"),
        ("SECRET_IN_DSL", "warning", "http", "/config/headers/6/value"),
        ("SECRET_IN_DSL", "warning", "http", "/config/headers/9/value"),
    ]


async def test_secret_warning_does_not_block() -> None:
    node = http(headers=[{"name": "Authorization", "value": "Bearer sk-live"}])
    assert view(await issues_of(chain(node))) == [
        ("SECRET_IN_DSL", "warning", "http", "/config/headers/0/value")
    ]


async def test_query_and_form_names() -> None:
    node = http(
        query=[{"name": "", "value": "1"}, {"name": "a\tb", "value": "2"}, {"name": "ok"}],
        body={"kind": "form", "form": [{"name": "", "value": "x"}]},
    )
    assert view(await issues_of(chain(node))) == [
        ("FIELD_REQUIRED", "error", "http", "/config/body/form/0/name"),
        ("FIELD_REQUIRED", "error", "http", "/config/query/0/name"),
        ("FIELD_INVALID", "error", "http", "/config/query/1/name"),
    ]


async def test_json_body() -> None:
    graph = chain(
        http("empty", body={"kind": "json", "content": " "}),
        http("broken", body={"kind": "json", "content": '{"a": }'}),
        http("text", body={"kind": "text", "content": "不是 JSON"}),
        http("none", body={"kind": "none", "content": "{"}),
    )
    assert view(await issues_of(graph)) == [
        ("FIELD_REQUIRED", "error", "empty", "/config/body/content"),
        ("FIELD_INVALID", "error", "broken", "/config/body/content"),
    ]


async def test_credential_is_required_once_chosen() -> None:
    node = http(auth={"kind": "credential", "credential_id": ""})
    assert view(await issues_of(chain(node))) == [
        ("FIELD_REQUIRED", "error", "http", "/config/auth/credential_id")
    ]


@pytest.mark.parametrize("timeout_ms", [HTTP_TIMEOUT_MIN_MS - 1, HTTP_TIMEOUT_MAX_MS + 1])
def test_timeout_range_is_in_the_schema(timeout_ms: int) -> None:
    with pytest.raises(ValidationError):
        HttpRequestConfig.model_validate({"timeout_ms": timeout_ms})


# ---------------------------------------------------------------- 引用


async def test_templates_are_checked_for_references() -> None:
    node = http(
        url=f"{API}{{{{#nobody.x#}}}}",
        query=[{"name": "f", "value": "{{#start.files#}}"}],
        headers=[{"name": "X-Later", "value": "{{#later.output#}}"}],
        body={"kind": "json", "content": '{"a": "{{#ghost.y#}}"}'},
    )
    later = {"id": "later", "type": "template", "config": {"template": "{{#http.body#}}"}}
    issues = await issues_of(chain(node, tail=(later,)))
    assert [(item.code.value, item.path, item.params) for item in issues] == [
        ("REF_NOT_FOUND", "/config/body/content", {"ref": "ghost.y"}),
        ("REF_NOT_UPSTREAM", "/config/headers/0/value", {"ref": "later.output"}),
        ("REF_TYPE_MISMATCH", "/config/query/0/value", {"ref": "start.files"}),
        ("REF_NOT_FOUND", "/config/url", {"ref": "nobody.x"}),
    ]


async def test_only_the_body_in_use_is_a_template() -> None:
    node = http(body={"kind": "none", "content": "{{#ghost.y#}}"})
    assert await issues_of(chain(node)) == []


# ---------------------------------------------------------------- 资源：经 toolhub 查地址和凭据


async def test_targets_are_asked_once_per_url_and_credential() -> None:
    """传的是地址模板原样：写死的部分、路径是否完整由 toolhub 判断（toolhub-v1.md 8.5）。"""
    toolhub = HttpTargets()
    credential = {"kind": "credential", "credential_id": "hcred_1"}
    templated = f"{API}{{{{#start.query#}}}}"
    graph = chain(
        http("a", url=templated, auth=credential),
        http("b", url=templated, auth=credential),
        http("c", url=templated),
        http("e", url="https://other.example.com/x"),
        http("d", url=""),
    )
    assert await checker(toolhub).check(graph, kind=graph.kind, with_permissions=True) == []
    assert sorted(toolhub.calls, key=str) == [
        ("https://api.example.com/v1/{{#start.query#}}", AGENT_ID, "hcred_1"),
        ("https://api.example.com/v1/{{#start.query#}}", AGENT_ID, None),
        ("https://other.example.com/x", AGENT_ID, None),
    ]


@pytest.mark.parametrize("with_permissions", [True, False])
async def test_target_codes_land_on_the_url_or_the_credential(with_permissions: bool) -> None:
    credential = {"kind": "credential", "credential_id": "hcred_1"}
    toolhub = HttpTargets(
        codes={
            ("https://blocked.example.com/", None): "HTTP_TARGET_NOT_ALLOWED",
            ("https://api.example.com/", "hcred_1"): "CREDENTIAL_ORIGIN_MISMATCH",
            ("https://gone.example.com/", "hcred_1"): "CREDENTIAL_NOT_FOUND",
            ("https://odd.example.com/", None): "SOMETHING_NEW",
        }
    )
    graph = chain(
        http("blocked", url="https://blocked.example.com/"),
        http("mismatch", url="https://api.example.com/", auth=credential),
        http("gone", url="https://gone.example.com/", auth=credential),
        http("odd", url="https://odd.example.com/"),
    )
    issues = await checker(toolhub).check(graph, kind=graph.kind, with_permissions=with_permissions)
    in_credential = {"credential_id": "hcred_1"}
    assert [(item.code.value, item.node_id, item.path, item.params) for item in issues] == [
        ("HTTP_TARGET_NOT_ALLOWED", "blocked", "/config/url", {}),
        ("CREDENTIAL_ORIGIN_MISMATCH", "mismatch", "/config/auth/credential_id", in_credential),
        ("CREDENTIAL_NOT_FOUND", "gone", "/config/auth/credential_id", in_credential),
        # 没有约定的码按地址不允许报：宁可拦下
        ("HTTP_TARGET_NOT_ALLOWED", "odd", "/config/url", {}),
    ]


async def test_graphs_without_http_or_tools_never_ask_toolhub() -> None:
    graph = chain({"id": "tpl", "type": "template", "config": {"template": "{{#start.query#}}"}})
    toolhub = HttpTargets()
    assert await checker(toolhub).check(graph, kind=graph.kind, with_permissions=True) == []
    assert toolhub.calls == []
    # 没装配 toolhub 也没关系：用不到
    assert await checker(None).check(graph, kind=graph.kind, with_permissions=True) == []


async def test_http_without_toolhub_is_a_wiring_error() -> None:
    graph = chain(http())
    with pytest.raises(ToolhubUnavailableError):
        await checker(None).check(graph, kind=graph.kind, with_permissions=False)
