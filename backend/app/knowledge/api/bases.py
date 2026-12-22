"""知识库接口（K2）：列表、新建、平台默认模型、详情、修改、删除、整库重建。

路径相对 /api/admin/v1/knowledge-bases。守卫：列表、平台默认模型只要求登录，列表按管理列表口径过滤
（带 action=use 时只留能用的）；新建要 knowledge.create；
其余按知识库的资源动作（view / edit / delete）：
一个动作也没有 404，缺所需动作 403（并记拒绝审计）。路径里的 kb_id 不是合法 UUID 时也是 404。

这里的守卫依赖和分页参数，文档、术语接口也直接用。
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Query, Response

from app.core.pagination import CursorPage
from app.iam.deps import IamStoreDep, current_principal, require_permission
from app.iam.permissions import ResourceType
from app.iam.resource_deps import (
    AuthorizedResource,
    require_listed_resource,
    require_resource,
)
from app.knowledge import bases_service
from app.knowledge.bases_service import KnowledgeContextDep
from app.knowledge.deps import KnowledgeSettingsDep, ModelHubPortDep, TaskQueueDep
from app.knowledge.model_access import ModelAccessDep
from app.knowledge.schemas.bases import (
    KbModelDefaultsOut,
    KnowledgeBaseCreateIn,
    KnowledgeBaseOut,
    KnowledgeBaseUpdateIn,
    ReindexIn,
    ReindexQueuedOut,
)

DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100
QUERY_MAX_LENGTH = 128
# 集合接口的路径：空串，最终路径不带尾斜杠。挂载时前缀要在 include 时给
# （router.py 就是这样做的），否则 FastAPI 报「前缀和路径不能同时为空」
COLLECTION_PATH = ""
# 要排在 /{kb_id} 之前：同一方法的路由按定义顺序匹配，排在后面会被当成知识库 id
MODEL_DEFAULTS_PATH = "/model-defaults"

router = APIRouter()

_KB = ResourceType.KNOWLEDGE_BASE
create_guard = require_permission("knowledge.create")
listed_guard = require_listed_resource(_KB, "kb_id")
view_guard = require_resource(_KB, "kb_id", "view")
edit_guard = require_resource(_KB, "kb_id", "edit")
delete_guard = require_resource(_KB, "kb_id", "delete")

ListedKb = Annotated[AuthorizedResource, Depends(listed_guard)]
ViewableKb = Annotated[AuthorizedResource, Depends(view_guard)]
EditableKb = Annotated[AuthorizedResource, Depends(edit_guard)]
DeletableKb = Annotated[AuthorizedResource, Depends(delete_guard)]

NameQuery = Annotated[str | None, Query(max_length=QUERY_MAX_LENGTH)]
PageCursor = Annotated[str | None, Query()]
PageLimit = Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)]
UseActionQuery = Annotated[Literal["use"] | None, Query()]


@router.get(COLLECTION_PATH, response_model=CursorPage[KnowledgeBaseOut])
async def list_knowledge_bases_endpoint(
    *,
    ctx: KnowledgeContextDep,
    store: IamStoreDep,
    q: NameQuery = None,
    action: UseActionQuery = None,
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
) -> CursorPage[KnowledgeBaseOut]:
    """q 按名称包含匹配；action=use 只列自己能用的（智能体选知识库用）。

    不带 action 时持有 manage_any 的人也列得出来，但 my_actions 里没有 view。
    """
    return await bases_service.list_knowledge_bases(
        ctx, store, q=q, action=action, cursor=cursor, limit=limit
    )


@router.post(
    COLLECTION_PATH,
    response_model=KnowledgeBaseOut,
    status_code=HTTPStatus.CREATED,
    dependencies=[Depends(create_guard)],
)
async def create_knowledge_base_endpoint(
    data: KnowledgeBaseCreateIn,
    *,
    ctx: KnowledgeContextDep,
    model_hub: ModelHubPortDep,
    access: ModelAccessDep,
) -> KnowledgeBaseOut:
    """新建人是所有者；向量空间不存在时 400 EMBEDDING_SPACE_NOT_FOUND。

    向量空间的模型和选的 OCR、重排等模型要有「使用」，否则 403 PERMISSION_DENIED。
    """
    return await bases_service.create_knowledge_base(ctx, data, model_hub=model_hub, access=access)


@router.get(
    MODEL_DEFAULTS_PATH,
    response_model=KbModelDefaultsOut,
    dependencies=[Depends(current_principal)],
)
async def get_model_defaults_endpoint(*, settings: KnowledgeSettingsDep) -> KbModelDefaultsOut:
    """平台有没有配默认的 OCR、重排、图片理解模型，只要求登录；选择框据此写「默认」或「未配置」。"""
    return bases_service.model_defaults(settings)


@router.get("/{kb_id}", response_model=KnowledgeBaseOut)
async def get_knowledge_base_endpoint(
    kb_id: str, *, kb: ListedKb, ctx: KnowledgeContextDep
) -> KnowledgeBaseOut:
    """和列表里的一项相同，有任一动作就给；文档、段落要 view。"""
    return await bases_service.get_knowledge_base(ctx.session, kb)


@router.patch("/{kb_id}", response_model=KnowledgeBaseOut)
async def update_knowledge_base_endpoint(
    kb_id: str,
    data: KnowledgeBaseUpdateIn,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    model_hub: ModelHubPortDep,
    access: ModelAccessDep,
) -> KnowledgeBaseOut:
    """改了分块策略、图片设置都不会自动重建，要重建时调 reindex。

    改了 OCR、重排等模型时，新选的要有「使用」，否则 403 PERMISSION_DENIED。
    """
    return await bases_service.update_knowledge_base(
        ctx, kb, data, model_hub=model_hub, access=access
    )


@router.delete("/{kb_id}", status_code=HTTPStatus.ACCEPTED, response_class=Response)
async def delete_knowledge_base_endpoint(
    kb_id: str, *, kb: DeletableKb, ctx: KnowledgeContextDep, queue: TaskQueueDep
) -> Response:
    """后台清理文档、向量、对象和授权行；接受之后这个知识库就按不存在处理。"""
    await bases_service.delete_knowledge_base(ctx, kb, queue=queue)
    return Response(status_code=HTTPStatus.ACCEPTED)


@router.post("/{kb_id}/reindex", response_model=ReindexQueuedOut, status_code=HTTPStatus.ACCEPTED)
async def reindex_knowledge_base_endpoint(
    kb_id: str,
    data: Annotated[ReindexIn | None, Body()] = None,
    *,
    kb: EditableKb,
    ctx: KnowledgeContextDep,
    queue: TaskQueueDep,
) -> ReindexQueuedOut:
    """库里已就绪的文档全部重建，返回排进队列的文档数；不带请求体等于 reparse=false。"""
    reparse = data.reparse if data is not None else False
    return await bases_service.reindex_knowledge_base(ctx, kb, reparse=reparse, queue=queue)
