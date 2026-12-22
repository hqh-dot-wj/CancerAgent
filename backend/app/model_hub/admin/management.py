"""管理面子门面（docs/design/model-hub-v2.md 第 6 节），经 ModelHubService.management 暴露。

admin_service.py 已超过 500 行，修改、启停、删除、换 Key、引用、测试都写在 admin/ 下：
供应商、凭据、节点在 provider_ops.py，公共件在 manage_base.py，PATCH 转列与校验在 updates.py，
连通测试在 connectivity.py，节点健康检查在 health.py。写操作写审计（和业务同一事务），
目录快照缓存由 ModelHubManageStore 写完后失效。删除模型、路由时一并删掉它的 IAM 授权行。
"""

from __future__ import annotations

from typing import Any

from app.model_hub.admin import errors
from app.model_hub.admin import updates as upd
from app.model_hub.admin.manage_base import Actor, ManagementDeps, require, status_of
from app.model_hub.admin.provider_ops import ProviderOps
from app.model_hub.admin.references import references_out
from app.model_hub.domain.references import ReferenceQuery
from app.model_hub.domain.snapshots import ModelSnapshot
from app.model_hub.resources import delete_model_grants
from app.model_hub.schemas import ModelOut, ModelRouteOut
from app.model_hub.schemas.manage import ModelUpdateIn, ReferencesOut, RouteTestOut, RouteUpdateIn

__all__ = ["Actor", "ManagementDeps", "ModelHubManagement"]

_MODEL = "model"
_ROUTE = "model_route"


class ModelHubManagement(ProviderOps):
    """供应商、凭据、节点、模型、路由、向量空间的详情、修改、启停、删除、引用与测试。"""

    # --- 模型 ---

    async def model_detail(self, model_id: str) -> ModelOut:
        return await self._model_out(await self._model(model_id))

    async def _check_model_changes(self, current: ModelSnapshot, changes: dict[str, Any]) -> None:
        """升级模型校验同新建；被向量空间引用的模型不能改 dims（空间的维度是定死的）。"""
        targets = {name: changes[name] for name in upd.UPGRADE_FIELDS if changes.get(name)}
        found = await self._deps.catalog.get_models_by_ids(list(targets.values()))
        for name, target_id in targets.items():
            need_vision = name == "vision_upgrade_model_id"
            issue = upd.upgrade_issue(
                found.get(target_id), need_vision=need_vision, model_id=current.id
            )
            if issue is not None:
                detail = f"升级目标 {target_id} {issue}"
                raise errors.bad_request("MODEL_UPGRADE_TARGET_INVALID", "升级目标模型无效", detail)
        new_params = changes.get("default_params", current.default_params)
        if upd.dims_of(new_params) == upd.dims_of(current.default_params):
            return
        spaces = await self._deps.catalog.list_embedding_spaces()
        if any(space.model_id == current.id for space in spaces):
            raise errors.field_locked("dims", "模型已被向量空间引用，向量维度不能修改")

    async def update_model(
        self, model_id: str, payload: ModelUpdateIn, *, actor: Actor
    ) -> ModelOut:
        """供应商、类别、模型名不能改；单价只影响之后的调用。"""
        current = await self._model(model_id)
        changes = upd.model_changes(payload)
        if not changes:
            return await self._model_out(current)
        await self._check_model_changes(current, changes)
        saved = await self._store().update_model(model_id, changes)
        await self._audit(
            actor,
            "model_hub.model.update",
            resource=(_MODEL, model_id),
            summary={"fields": sorted(changes)},
        )
        return await self._model_out(require(saved, errors.model_not_found(model_id)))

    async def set_model_enabled(self, model_id: str, *, enabled: bool, actor: Actor) -> ModelOut:
        current = await self._model(model_id)
        status, verb = status_of(enabled)
        saved = await self._store().set_model_status(model_id, status)
        await self._audit(
            actor,
            f"model_hub.model.{verb}",
            resource=(_MODEL, model_id),
            summary={"status_before": current.status.value, "status_after": status.value},
        )
        return await self._model_out(require(saved, errors.model_not_found(model_id)))

    async def delete_model(self, model_id: str, *, actor: Actor) -> None:
        current = await self._model(model_id)
        refs = await self._references(ReferenceQuery(model_ids=(model_id,)))
        if refs:
            raise errors.resource_in_use(len(refs))
        await self._store().delete_model(model_id)
        removed = await delete_model_grants(self._deps.audit_session, model_id)
        await self._audit(
            actor,
            "model_hub.model.delete",
            resource=(_MODEL, model_id),
            summary={
                "provider_id": current.provider_id,
                "model_name": current.model_name,
                "grants_removed": removed,
            },
        )

    async def model_references(self, model_id: str) -> ReferencesOut:
        await self._model(model_id)
        return references_out(await self._references(ReferenceQuery(model_ids=(model_id,))))

    # --- 路由 ---

    async def route_detail(self, route_id: str) -> ModelRouteOut:
        return await self._route_out(await self._route(route_id))

    async def update_route(
        self, route_id: str, payload: RouteUpdateIn, *, actor: Actor
    ) -> ModelRouteOut:
        """别名、类别不能改；改了模型或驻留上限时按新建同口径校验。"""
        current = await self._route(route_id)
        changes = upd.route_changes(payload)
        if not changes:
            return await self._route_out(current)
        if changes.keys() & upd.ROUTE_TARGET_FIELDS:
            targets = upd.RouteTargets.after(current, changes)
            models = await self._deps.catalog.get_models_by_ids(targets.model_ids())
            providers = await self._deps.catalog.get_providers_by_ids(
                [m.provider_id for m in models.values()]
            )
            upd.check_route_targets(targets, models, providers)
        saved = await self._store().update_route(route_id, changes)
        await self._audit(
            actor,
            "model_hub.route.update",
            resource=(_ROUTE, route_id),
            summary={"alias": current.alias, "fields": sorted(changes)},
        )
        return await self._route_out(require(saved, errors.route_not_found(route_id)))

    async def set_route_enabled(
        self, route_id: str, *, enabled: bool, actor: Actor
    ) -> ModelRouteOut:
        current = await self._route(route_id)
        status, verb = status_of(enabled)
        saved = await self._store().set_route_status(route_id, status)
        await self._audit(
            actor,
            f"model_hub.route.{verb}",
            resource=(_ROUTE, route_id),
            summary={
                "alias": current.alias,
                "status_before": current.status.value,
                "status_after": status.value,
            },
        )
        return await self._route_out(require(saved, errors.route_not_found(route_id)))

    async def delete_route(self, route_id: str, *, actor: Actor) -> None:
        """被知识库设置或配置默认路由引用时 409。"""
        current = await self._route(route_id)
        refs = await self._references(ReferenceQuery(route_aliases=(current.alias,)))
        if refs:
            raise errors.resource_in_use(len(refs))
        await self._store().delete_route(route_id)
        removed = await delete_model_grants(self._deps.audit_session, route_id)
        await self._audit(
            actor,
            "model_hub.route.delete",
            resource=(_ROUTE, route_id),
            summary={"alias": current.alias, "grants_removed": removed},
        )

    async def route_references(self, route_id: str) -> ReferencesOut:
        current = await self._route(route_id)
        query = ReferenceQuery(route_aliases=(current.alias,))
        return references_out(await self._references(query))

    async def test_route(self, route_id: str, *, actor: Actor) -> RouteTestOut:
        current = await self._route(route_id)
        result = await self._probes.test_route(current)
        await self._audit(
            actor,
            "model_hub.route.test",
            resource=(_ROUTE, route_id),
            summary={
                "alias": current.alias,
                "ok": result.ok,
                "served_model_id": result.served_model_id,
            },
        )
        return result

    # --- 向量空间 ---

    async def space_references(self, space_id: int) -> ReferencesOut:
        space = await self._deps.catalog.get_embedding_space(space_id)
        require(space, errors.space_not_found(space_id))
        return references_out(await self._references(ReferenceQuery(space_ids=(space_id,))))
