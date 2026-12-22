"""知识检索节点（docs/design/agent-v1.md 第 3.2 节）。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.agent.dsl.node_base import (
    BOTH_KINDS,
    KB_IDS_MAX,
    NodeBase,
    NodeSpec,
    NodeType,
    OutputDecl,
    TemplateSite,
    default_retrieval_options,
    no_ref_sites,
    out_handle,
)
from app.agent.dsl.types import DslModel, ResourceId, Template, VarType
from app.agent.enums import AgentKind
from app.knowledge.schemas.common import RetrievalOptions

# 每项是 {paragraph_id, kb_id, document_id, document_name, title_path, content, page_start,
# page_end, score}
KNOWLEDGE_RETRIEVAL_OUTPUTS = (OutputDecl("result", VarType.ARRAY_OBJECT),)


class KnowledgeRetrievalConfig(DslModel):
    """知识检索的配置。没检索到时 result 是空数组，节点仍算成功。"""

    query: Template = ""
    kb_ids: list[ResourceId] = Field(default_factory=list, max_length=KB_IDS_MAX)
    options: RetrievalOptions = Field(default_factory=default_retrieval_options)


class KnowledgeRetrievalNode(NodeBase):
    """知识检索节点。"""

    type: Literal[NodeType.KNOWLEDGE_RETRIEVAL]
    config: KnowledgeRetrievalConfig = Field(default_factory=KnowledgeRetrievalConfig)


def knowledge_retrieval_outputs(
    config: KnowledgeRetrievalConfig, kind: AgentKind
) -> tuple[OutputDecl, ...]:
    return KNOWLEDGE_RETRIEVAL_OUTPUTS


def knowledge_retrieval_template_sites(
    config: KnowledgeRetrievalConfig,
) -> tuple[TemplateSite, ...]:
    return (TemplateSite("/config/query", config.query),)


KNOWLEDGE_RETRIEVAL_SPEC = NodeSpec(
    type=NodeType.KNOWLEDGE_RETRIEVAL,
    node_model=KnowledgeRetrievalNode,
    config_model=KnowledgeRetrievalConfig,
    kinds=BOTH_KINDS,
    milestone="M2.1",
    supports_error_policy=True,
    outputs=knowledge_retrieval_outputs,
    handles=out_handle,
    ref_sites=no_ref_sites,
    template_sites=knowledge_retrieval_template_sites,
)
