"""模型中心管理路由的公共依赖：门面装配、读写守卫、模型和路由列表的守卫与操作人。

依赖函数由 router.get_model_hub_service 搬来（docs/design/model-hub-v2.md 第 8.1 节）：改名去掉
get_ 前缀（它会提交事务，不是查询函数），装配改走 ModelHubDeps。router.py 以原名再导出，
测试里的 dependency_overrides 不用改。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from http import HTTPStatus
from typing import Annotated, Literal

from fastapi import Depends, Query, Request

from app.core.errors import AppError
from app.iam.deps import (
    AuditSinkDep,
    PrincipalDep,
    record_denial,
    register_guard,
    require_permission,
)
from app.iam.errors import forbidden
from app.iam.permissions import ResourceType
from app.iam.principal import Principal
from app.iam.visibility import VisibleScope, visible_scope
from app.model_hub.admin.management import Actor
from app.model_hub.service import ModelHubDeps, ModelHubService, build_model_hub_service

__all__ = [
    "LIST_GUARD_LABEL",
    "ListAccess",
    "ListAccessDep",
    "ManagerDep",
    "ReaderDep",
    "ServiceDep",
    "actor_of",
    "list_guard",
    "manage_guard",
    "provide_model_hub_service",
    "read_guard",
]

MODEL_READ = "model.read"
# 读模型、路由、向量空间、预设要「查看模型」；供应商列表含凭据前缀和内网推理节点地址，
# 连通性测试会用真实密钥调用模型、产生费用，二者与全部写操作一样要「管理模型」
read_guard = require_permission(MODEL_READ)
manage_guard = require_permission("model.manage")

UseAction = Literal["use"]
# 模型、路由列表的守卫标签：不带 action 时同 read_guard，带 action=use 时只要求登录
LIST_GUARD_LABEL = f"permission:{MODEL_READ}|action=use"


@dataclass(frozen=True, slots=True)
class ListAccess:
    """模型、路由列表的调用人和口径（docs/design/agent-v1.md 第 18.4 节）。"""

    principal: Principal
    action: UseAction | None

    def use_scope(self) -> VisibleScope:
        """只留调用人能用的行；持有 model.manage 的人整类可见。"""
        return visible_scope(self.principal, ResourceType.MODEL, action="use")


async def _resolve_list_access(
    request: Request,
    principal: PrincipalDep,
    audit: AuditSinkDep,
    action: Annotated[UseAction | None, Query()] = None,
) -> ListAccess:
    """画布要选模型，被授了智能体编辑权的人不一定有 model.read：带 action=use 时只要求登录，
    返回的只是他能用的、不含供应商和凭据的字段；不带时照旧要 model.read。
    """
    if action is None and not principal.has(MODEL_READ):
        await record_denial(
            request,
            audit,
            principal,
            error_code="PERMISSION_DENIED",
            summary={"permission": MODEL_READ},
        )
        raise forbidden()
    return ListAccess(principal=principal, action=action)


list_guard = register_guard(_resolve_list_access, LIST_GUARD_LABEL)
ListAccessDep = Annotated[ListAccess, Depends(list_guard)]


async def provide_model_hub_service(request: Request) -> AsyncIterator[ModelHubService]:
    """从 FastAPI app.state 装配事务级 ModelHubService（测试可通过 dependency_overrides 替换）。"""
    deps = ModelHubDeps.from_app_state(request.app.state)
    if deps is None or deps.session_factory is None:
        raise AppError(
            status_code=HTTPStatus.SERVICE_UNAVAILABLE,
            code="MODEL_HUB_UNINITIALIZED",
            title="模型中心服务尚未完成初始化",
            detail="数据库会话工厂或信封加密器未就绪",
        )
    async with deps.session_factory() as db_session:
        try:
            yield build_model_hub_service(deps, db_session)
            await db_session.commit()
        except Exception:
            await db_session.rollback()
            raise


ServiceDep = Annotated[ModelHubService, Depends(provide_model_hub_service)]
# 写接口在装饰器里也挂 manage_guard：装饰器依赖最先执行，未授权的请求不会先开数据库会话；
# 参数里的同一个依赖直接复用这次结果
ManagerDep = Annotated[Principal, Depends(manage_guard)]
ReaderDep = Annotated[Principal, Depends(read_guard)]


def actor_of(principal: Principal) -> Actor:
    """写操作进审计的操作人。"""
    return Actor(actor_id=principal.user_id, client_ip=principal.client_ip)
