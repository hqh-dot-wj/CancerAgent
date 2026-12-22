"""HTTP 请求节点（docs/design/agent-v1.md 第 3.3 节；toolhub-v1.md 第 5、6 节）。

地址是模板，但协议、主机、端口要写死，第一个占位符只能出现在路径或查询串里，发布时才能按出网白名单
检查：写法不对的在取值校验里报（FIELD_INVALID，/config/url），白名单不放行的由资源校验报
（HTTP_TARGET_NOT_ALLOWED），画布都就地标红。占位符替换出的值按位置编码：地址、请求体由 runtime
的执行器渲染编码，查询参数由 toolhub 编码后追加（toolhub-v1.md 8.6 的 HttpCall）。
非 2xx 不算失败，交给下游按 status_code 判断。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from app.agent.dsl.node_base import (
    BOTH_KINDS,
    NodeBase,
    NodeSpec,
    NodeType,
    OutputDecl,
    TemplateSite,
    no_ref_sites,
    out_handle,
)
from app.agent.dsl.types import DslModel, ResourceId, Template, VarType
from app.agent.enums import AgentKind

HTTP_PAIRS_MAX = 20
HTTP_PAIR_NAME_MAX_LENGTH = 128
HTTP_TIMEOUT_DEFAULT_MS = 10000
HTTP_TIMEOUT_MIN_MS = 1000
HTTP_TIMEOUT_MAX_MS = 60000
HTTP_REQUEST_OUTPUTS = (
    OutputDecl("status_code", VarType.NUMBER),
    OutputDecl("headers", VarType.OBJECT),
    OutputDecl("body", VarType.STRING),
    OutputDecl("json", VarType.OBJECT),
)

HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
HttpBodyKind = Literal["none", "json", "form", "text"]


class HttpPair(DslModel):
    """查询参数、请求头、表单里的一项。名字的格式由发布校验查，值是模板。"""

    name: str = Field(default="", max_length=HTTP_PAIR_NAME_MAX_LENGTH)
    value: Template = ""


class HttpBody(DslModel):
    """请求体。json、text 用 content；form 用 form。"""

    kind: HttpBodyKind = "none"
    content: Template = ""
    form: list[HttpPair] = Field(default_factory=list, max_length=HTTP_PAIRS_MAX)


class HttpAuthNone(DslModel):
    kind: Literal["none"] = "none"


class HttpAuthCredential(DslModel):
    """用这个智能体在 toolhub 里存的 HTTP 凭据（hcred_…），凭据绑定了目标源。"""

    kind: Literal["credential"]
    credential_id: ResourceId = ""


type HttpAuth = Annotated[HttpAuthNone | HttpAuthCredential, Field(discriminator="kind")]


class HttpRequestConfig(DslModel):
    """HTTP 请求的配置。"""

    method: HttpMethod = "GET"
    url: Template = Field(default="", description="协议、主机、端口写死，占位符只在路径或查询串")
    query: list[HttpPair] = Field(default_factory=list, max_length=HTTP_PAIRS_MAX)
    headers: list[HttpPair] = Field(default_factory=list, max_length=HTTP_PAIRS_MAX)
    body: HttpBody = Field(default_factory=HttpBody)
    auth: HttpAuth = Field(default_factory=HttpAuthNone)
    timeout_ms: int = Field(
        default=HTTP_TIMEOUT_DEFAULT_MS, ge=HTTP_TIMEOUT_MIN_MS, le=HTTP_TIMEOUT_MAX_MS
    )


class HttpRequestNode(NodeBase):
    """HTTP 请求节点。"""

    type: Literal[NodeType.HTTP_REQUEST]
    config: HttpRequestConfig = Field(default_factory=HttpRequestConfig)


def http_request_outputs(config: HttpRequestConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    return HTTP_REQUEST_OUTPUTS


def _pair_sites(path: str, pairs: list[HttpPair]) -> tuple[TemplateSite, ...]:
    return tuple(
        TemplateSite(f"{path}/{index}/value", item.value) for index, item in enumerate(pairs)
    )


def http_request_template_sites(config: HttpRequestConfig) -> tuple[TemplateSite, ...]:
    """地址、查询参数和请求头的值、请求体；请求体只算当前 kind 用到的那部分。"""
    body = config.body
    body_sites: tuple[TemplateSite, ...] = ()
    if body.kind in ("json", "text"):
        body_sites = (TemplateSite("/config/body/content", body.content),)
    elif body.kind == "form":
        body_sites = _pair_sites("/config/body/form", body.form)
    return (
        TemplateSite("/config/url", config.url),
        *_pair_sites("/config/query", config.query),
        *_pair_sites("/config/headers", config.headers),
        *body_sites,
    )


HTTP_REQUEST_SPEC = NodeSpec(
    type=NodeType.HTTP_REQUEST,
    node_model=HttpRequestNode,
    config_model=HttpRequestConfig,
    kinds=BOTH_KINDS,
    milestone="M2.3",
    supports_error_policy=True,
    outputs=http_request_outputs,
    handles=out_handle,
    ref_sites=no_ref_sites,
    template_sites=http_request_template_sites,
)
