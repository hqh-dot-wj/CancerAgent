"""知识库接口的依赖：模型中心、对象存储、任务队列、配置。

路由测试用 app.dependency_overrides 把这几个换成替身（tests/helpers/knowledge_app.py）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from app.core.config import Settings
from app.iam.deps import DbSessionDep, app_settings
from app.iam.errors import uninitialized
from app.knowledge.ports import ModelHubPort, ObjectStorage, TaskQueue
from app.model_hub.service import ModelHubDeps, build_model_hub_service

__all__ = [
    "KnowledgeSettingsDep",
    "ModelHubPortDep",
    "ObjectStorageDep",
    "TaskQueueDep",
    "get_model_hub_port",
    "get_object_storage",
    "get_task_queue",
]


def get_model_hub_port(request: Request, session: DbSessionDep) -> ModelHubPort:
    """和请求共用一个会话：模型中心里的读写随请求一起提交或回滚。"""
    deps = ModelHubDeps.from_app_state(request.app.state)
    if deps is None:
        raise uninitialized("模型中心未就绪")
    return build_model_hub_service(deps, session)


def get_object_storage(request: Request) -> ObjectStorage:
    storage = getattr(request.app.state, "storage", None)
    if storage is None:
        raise uninitialized("对象存储未就绪")
    port: ObjectStorage = storage
    return port


def get_task_queue(request: Request) -> TaskQueue:
    queue = getattr(request.app.state, "task_queue", None)
    if queue is None:
        raise uninitialized("任务队列未就绪")
    port: TaskQueue = queue
    return port


ModelHubPortDep = Annotated[ModelHubPort, Depends(get_model_hub_port)]
ObjectStorageDep = Annotated[ObjectStorage, Depends(get_object_storage)]
TaskQueueDep = Annotated[TaskQueue, Depends(get_task_queue)]
KnowledgeSettingsDep = Annotated[Settings, Depends(app_settings)]
