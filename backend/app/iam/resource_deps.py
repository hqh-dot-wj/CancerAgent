"""资源守卫：单个资源的动作检查（路由依赖、服务层）与列表 my_actions 的批量计算。

- 对资源一个动作也没有 → 404 RESOURCE_NOT_FOUND，不暴露「这个 id 存在」；
- 有别的动作、唯独缺所需动作 → 403，并写一条拒绝审计；
- 详情页的基本信息（require_listed_resource）：有任一动作就放行，即能在管理列表里看到它。

身份只来自 PrincipalDep。守卫函数除了依赖项没有别的参数，请求里的查询参数影响不到判断。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from fastapi import Request

from app.core.audit import AuditSink
from app.core.errors import AppError
from app.iam.authz import allowed_actions, required_level
from app.iam.deps import AuditSinkDep, IamStoreDep, PrincipalDep, record_denial, register_guard
from app.iam.errors import forbidden, not_found
from app.iam.permissions import ACTION_LEVEL, Level, ResourceType
from app.iam.ports import GrantStore
from app.iam.principal import Principal
from app.iam.resources import BoundResources, BoundResourcesDep, ResourceRef

RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"
PERMISSION_DENIED = "PERMISSION_DENIED"
# require_listed_resource 守卫标签的末段，占动作名的位置；不是动作，不能拿去授权
LISTED = "listed"


@dataclass(frozen=True, slots=True)
class AuthorizedResource:
    """通过资源守卫的资源。

    actions：当前登录人在它上面的全部动作，即接口返回的 my_actions。
    granted：本人各主体的最高授权级别（不含所有者身份），算可授级别、能否改删授权行时直接用。
    """

    ref: ResourceRef
    actions: frozenset[str]
    granted: Level | None = None


def resource_not_found() -> AppError:
    return not_found(code=RESOURCE_NOT_FOUND, title="资源不存在")


async def _granted_level(principal: Principal, store: GrantStore, ref: ResourceRef) -> Level | None:
    levels = await store.list_max_grant_levels(
        ref.resource_type, [ref.resource_id], principal.subjects()
    )
    return levels.get(ref.resource_id)


async def _listed(principal: Principal, store: GrantStore, ref: ResourceRef) -> AuthorizedResource:
    """一个动作也没有 → 404：资源对他「不存在」，也就不出现在他的管理列表里。"""
    granted = await _granted_level(principal, store, ref)
    actions = allowed_actions(principal, ref, granted)
    if not actions:
        raise resource_not_found()
    return AuthorizedResource(ref=ref, actions=actions, granted=granted)


async def _authorize(
    principal: Principal,
    store: GrantStore,
    ref: ResourceRef,
    action: str,
    *,
    request: Request,
    audit: AuditSink,
) -> AuthorizedResource:
    """该类资源没有 action 这个动作时，按「缺所需动作」处理（有别的动作 403，否则 404）。"""
    authorized = await _listed(principal, store, ref)
    if action not in authorized.actions:
        await record_denial(
            request,
            audit,
            principal,
            error_code=PERMISSION_DENIED,
            summary={"action": action},
            resource_type=ref.resource_type.value,
            resource_id=ref.resource_id,
            resource_name=ref.name,
        )
        raise forbidden()
    return authorized


async def authorize_resource(
    principal: Principal,
    store: GrantStore,
    ref: ResourceRef,
    action: str,
    *,
    request: Request,
    audit: AuditSink,
) -> frozenset[str]:
    """检查一个资源上的一个动作，返回全部动作。

    服务层用它逐个复核请求体里引用的资源（如把知识库绑到智能体）。
    该类资源没有这个动作时抛 ValueError：那是调用方写错了，不能悄悄变成 403。
    """
    required_level(ref.resource_type, action)
    authorized = await _authorize(principal, store, ref, action, request=request, audit=audit)
    return authorized.actions


async def batch_allowed_actions(
    principal: Principal, store: GrantStore, refs: Iterable[ResourceRef]
) -> dict[str, frozenset[str]]:
    """列表接口算每一项的 my_actions：同一类资源只查一次授权表。混入别的类型抛 ValueError。"""
    items = tuple(refs)
    if not items:
        return {}
    types = {ref.resource_type for ref in items}
    if len(types) > 1:
        raise ValueError("batch_allowed_actions 一次只能算一类资源")
    (rtype,) = types
    ids = list(dict.fromkeys(ref.resource_id for ref in items))
    levels = await store.list_max_grant_levels(rtype, ids, principal.subjects())
    return {
        ref.resource_id: allowed_actions(principal, ref, levels.get(ref.resource_id))
        for ref in items
    }


def require_resource(
    resource_type: ResourceType, param: str, action: str
) -> Callable[..., Awaitable[AuthorizedResource]]:
    """资源守卫：从路径参数 param 取资源 id，要求当前登录人能对它做 action。

    定义时校验 action 属于该类资源，未知抛 ValueError。依次判断：类型未注册或资源不存在 → 404，
    一个动作也没有 → 404，缺 action → 403；通过时返回 AuthorizedResource。
    """
    rtype = ResourceType(resource_type)
    required_level(rtype, action)
    if not param:
        raise ValueError("param 不能为空")

    # FastAPI 按关键字传依赖，参数顺序即解析顺序：先认证（401），再找资源（404）
    async def _guard(
        request: Request,
        *,
        principal: PrincipalDep,
        resources: BoundResourcesDep,
        store: IamStoreDep,
        audit: AuditSinkDep,
    ) -> AuthorizedResource:
        ref = await _resolve(resources, rtype, _path_param(request, param))
        return await _authorize(principal, store, ref, action, request=request, audit=audit)

    return register_guard(_guard, f"resource:{rtype.value}:{action}")


def require_listed_resource(
    resource_type: ResourceType, param: str
) -> Callable[..., Awaitable[AuthorizedResource]]:
    """详情页基本信息的资源守卫：有任一动作（能在管理列表里看到它）就放行，否则 404。

    只有 *.manage_any 的人没有 view，也要能打开详情页去授权、转移、删除。放行给他的只是管理列表里
    本来就有的名称、所有者、版本这类信息；草稿、文档、段落这些内容仍由 view 守卫。
    """
    rtype = ResourceType(resource_type)
    if not param:
        raise ValueError("param 不能为空")

    async def _guard(
        request: Request,
        *,
        principal: PrincipalDep,
        resources: BoundResourcesDep,
        store: IamStoreDep,
    ) -> AuthorizedResource:
        ref = await _resolve(resources, rtype, _path_param(request, param))
        return await _listed(principal, store, ref)

    return register_guard(_guard, f"resource:{rtype.value}:{LISTED}")


def require_path_resource(
    type_param: str, id_param: str, action: str
) -> Callable[..., Awaitable[AuthorizedResource]]:
    """资源类型也取自路径的资源守卫，供 /resources/{resource_type}/{resource_id}/... 这类通用接口。

    类型不认识、未注册或资源不存在 → 404；该类资源没有 action 时按缺动作处理（403 或 404）。
    定义时 action 必须至少属于一类资源，否则抛 ValueError。
    """
    if not any(action in levels for levels in ACTION_LEVEL.values()):
        raise ValueError(f"没有任何资源类型有动作: {action}")
    if not type_param or not id_param:
        raise ValueError("type_param、id_param 不能为空")

    async def _guard(
        request: Request,
        *,
        principal: PrincipalDep,
        resources: BoundResourcesDep,
        store: IamStoreDep,
        audit: AuditSinkDep,
    ) -> AuthorizedResource:
        rtype = _path_resource_type(request, type_param)
        ref = await _resolve(resources, rtype, _path_param(request, id_param))
        return await _authorize(principal, store, ref, action, request=request, audit=audit)

    return register_guard(_guard, f"resource:*:{action}")


def _path_resource_type(request: Request, param: str) -> ResourceType:
    raw = _path_param(request, param)
    try:
        return ResourceType(raw)
    except ValueError:
        raise resource_not_found() from None


def _path_param(request: Request, param: str) -> str:
    value = request.path_params.get(param)
    if value is None:
        # 路由模板里没有这个参数是接线错误：按 500 暴露出来，不当成 404 藏起来
        raise RuntimeError(f"路由缺少路径参数 {param}")
    return str(value)


async def _resolve(
    resources: BoundResources, resource_type: ResourceType, resource_id: str
) -> ResourceRef:
    resolver = resources.resolver(resource_type)
    if resolver is None:
        raise resource_not_found()
    ref = await resolver.get_resource(resource_id)
    if ref is None:
        raise resource_not_found()
    if ref.resource_type != resource_type:
        # 解析器返回了别的类型，按它算权限会张冠李戴：当作接线错误拒绝
        raise RuntimeError(f"{resource_type.value} 的解析器返回了 {ref.resource_type} 类型的资源")
    return ref
