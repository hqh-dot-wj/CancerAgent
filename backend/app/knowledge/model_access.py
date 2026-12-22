"""知识库选用模型时检查「使用」授权（docs/design/agent-v1.md 第 18.6 节，knowledge-v1.md 第 0 节）。

新建知识库（向量空间的模型和库上选的模型）、改库上的模型设置、发起换模型时调用；
命中测试、评测作业、合成评测题、生成段落问题自选了模型时也调用（不自选、用库上配的不查）：
所选模型或路由要对当前登录人有 use，否则 403 PERMISSION_DENIED（IAM 的错误码），并记一条
authz.denied，资源列写第一个没有使用权的模型。

模型 id、路由别名由模型中心的 describe_targets 换成 IAM 资源 id，一次批量查询、一次查授权。
模型中心里查不到的目标不在这里拦：存在性照旧在用到时由模型中心判断（schemas/bases.py 的 ModelRef）。
没在请求里改动的模型不查：模型后来收回了授权的库，仍能改名字、改别的设置。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import AuditSink
from app.iam.deps import AuditSinkDep, DbSessionDep, IamStoreDep, PrincipalDep, record_denial
from app.iam.errors import forbidden
from app.iam.permissions import ResourceType
from app.iam.ports import GrantStore
from app.iam.principal import Principal
from app.iam.resource_deps import PERMISSION_DENIED, batch_allowed_actions
from app.iam.resources import ResourceRef
from app.knowledge.ports import ModelHubPort
from app.knowledge.schemas.common import RetrievalOptions
from app.model_hub.targets import TargetDescription, describe_targets

__all__ = [
    "MODEL_FIELDS",
    "OPTION_MODEL_FIELDS",
    "ModelAccess",
    "ModelAccessDep",
    "model_access",
]

USE_ACTION = "use"
# 知识库上可以选模型或路由的字段：新建、修改时都按这几个查
MODEL_FIELDS = (
    "ocr_model_or_route",
    "rerank_model_or_route",
    "figure_model_or_route",
    "query_model_or_route",
)
# 单次检索可以自选的模型：命中测试、评测作业的 options 里
OPTION_MODEL_FIELDS = ("rerank_model_or_route", "query_model_or_route")


@dataclass(frozen=True, slots=True)
class ModelAccess:
    """和守卫同一个请求、会话、IAM 存储；request 给拒绝审计取接口路径。"""

    request: Request
    principal: Principal
    store: GrantStore
    audit: AuditSink
    session: AsyncSession

    async def ensure_usable(self, targets: Iterable[str | None]) -> None:
        """targets 里的空值跳过；有一个没有使用权就 403。"""
        wanted = [target for target in dict.fromkeys(targets) if target]
        if not wanted:
            return
        described = list((await describe_targets(self.session, wanted)).values())
        refs = [
            ResourceRef(ResourceType.MODEL, item.resource_id, owner_id=None, name=item.name)
            for item in described
        ]
        actions = await batch_allowed_actions(self.principal, self.store, refs)
        denied = [item for item in described if USE_ACTION not in actions[item.resource_id]]
        if denied:
            await self._record_denial(denied)
            names = "、".join(item.target for item in denied)
            raise forbidden(title="没有权限使用所选模型", detail=f"没有使用权：{names}")

    async def ensure_options_usable(self, options: RetrievalOptions | None) -> None:
        """命中测试、评测作业自选的重排、改写模型。"""
        if options is not None:
            await self.ensure_usable(getattr(options, name) for name in OPTION_MODEL_FIELDS)

    async def ensure_space_usable(self, model_hub: ModelHubPort, space_id: int) -> None:
        """向量空间的模型；空间不存在时不拦，由后面的业务校验报 EMBEDDING_SPACE_NOT_FOUND。"""
        space = await model_hub.get_embedding_space(space_id)
        if space is not None:
            await self.ensure_usable([space.model_id])

    async def _record_denial(self, denied: list[TargetDescription]) -> None:
        first = denied[0]
        await record_denial(
            self.request,
            self.audit,
            self.principal,
            error_code=PERMISSION_DENIED,
            summary={"action": USE_ACTION, "targets": [item.target for item in denied]},
            resource_type=ResourceType.MODEL.value,
            resource_id=first.resource_id,
            resource_name=first.name,
        )


async def model_access(
    request: Request,
    *,
    principal: PrincipalDep,
    store: IamStoreDep,
    audit: AuditSinkDep,
    session: DbSessionDep,
) -> ModelAccess:
    """只做装配：同一请求内 principal、会话、存储都有缓存。"""
    return ModelAccess(
        request=request, principal=principal, store=store, audit=audit, session=session
    )


ModelAccessDep = Annotated[ModelAccess, Depends(model_access)]
