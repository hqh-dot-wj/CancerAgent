"""平台装配：各资源模块的 IAM 解析器在这里统一登记。

api（app/main.py）和 worker（app/runtime/deps.py）共用这一份。少登记一种，这类资源的守卫
一律按「不存在」处理（404）；运行时复查查不到模型，报没有使用权。
"""

from __future__ import annotations

from app.agent.resources import register_agent_resources
from app.iam.resources import ResourceRegistry
from app.knowledge.resources import register_knowledge_resources
from app.model_hub.resources import register_model_resources
from app.toolhub.resources import register_toolhub_resources

__all__ = ["register_all_resolvers"]


def register_all_resolvers(registry: ResourceRegistry) -> None:
    register_knowledge_resources(registry)
    register_model_resources(registry)
    register_agent_resources(registry)
    register_toolhub_resources(registry)
