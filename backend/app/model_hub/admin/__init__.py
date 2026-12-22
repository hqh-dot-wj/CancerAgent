"""模型中心管理面子门面：修改、启停、删除、引用、测试与用量查询（docs/design/model-hub-v2.md）。

只由 service.py 装配、经 ModelHubService.management / usage 暴露；其他模块不直接 import。
"""

from app.model_hub.admin.management import Actor, ManagementDeps, ModelHubManagement
from app.model_hub.admin.references import ModelReferenceRegistry, ModelReferenceSource
from app.model_hub.admin.usage import ModelHubUsage, UsageDeps, usage_query_from

__all__ = [
    "Actor",
    "ManagementDeps",
    "ModelHubManagement",
    "ModelHubUsage",
    "ModelReferenceRegistry",
    "ModelReferenceSource",
    "UsageDeps",
    "usage_query_from",
]
