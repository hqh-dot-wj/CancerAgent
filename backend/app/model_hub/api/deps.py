"""模型中心管理路由的公共依赖：门面装配、两个守卫与操作人。

依赖函数由 router.get_model_hub_service 搬来（docs/design/model-hub-v2.md 第 8.1 节）：改名去掉
get_ 前缀（它会提交事务，不是查询函数），装配改走 ModelHubDeps。router.py 以原名再导出，
测试里的 dependency_overrides 不用改。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, Request

from app.core.errors import AppError
from app.iam.deps import require_permission
from app.iam.principal import Principal
from app.model_hub.admin.management import Actor
from app.model_hub.service import ModelHubDeps, ModelHubService, build_model_hub_service

__all__ = [
    "ManagerDep",
    "ReaderDep",
    "ServiceDep",
    "actor_of",
    "manage_guard",
    "provide_model_hub_service",
    "read_guard",
]

# 读模型、路由、向量空间、预设要「查看模型」；供应商列表含凭据前缀和内网推理节点地址，
# 连通性测试会用真实密钥调用模型、产生费用，二者与全部写操作一样要「管理模型」
read_guard = require_permission("model.read")
manage_guard = require_permission("model.manage")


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
