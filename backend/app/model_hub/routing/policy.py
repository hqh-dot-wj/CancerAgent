"""四层自愈与双向动态升降级路由器（批量预加载无 N+1 查询 + 能力守卫 + 数据驻留边界）。"""

from __future__ import annotations

from collections.abc import Sequence
from http import HTTPStatus

from app.core.errors import AppError
from app.model_hub.domain.enums import (
    DataResidency,
    ModelCapability,
    ModelCategory,
    ModelTier,
    ResourceStatus,
)
from app.model_hub.domain.exceptions import ModelGatewayError, SovereigntyViolationError
from app.model_hub.domain.ports import ModelCatalogStore
from app.model_hub.domain.snapshots import (
    ModelSnapshot,
    ProviderSnapshot,
    ResolvedCandidate,
)

_CONTEXT_WATERMARK_RATIO = 0.85


def ensure_enabled_target(model: ModelSnapshot, provider: ProviderSnapshot) -> None:
    """不经规划器的调用（向量化、向量探针）按规划器同一口径拒绝已停用的模型和供应商。

    抛 ModelGatewayError：知识库入库按网关错误收口，不会因为停用把 worker 打崩。
    """
    if model.status == ResourceStatus.ENABLED and provider.status == ResourceStatus.ENABLED:
        return
    raise ModelGatewayError(
        status_code=HTTPStatus.NOT_FOUND,
        code="MODEL_NOT_FOUND_OR_DISABLED",
        title="目标模型不存在或已停用",
        detail=f"模型 {model.display_name} 或其供应商 {provider.name} 已停用",
    )


class ModelRoutingPlanner:
    """编排一次请求的完整有序（主模型/升降级目标 -> 同模型跨渠道 -> 异构备用链）执行计划。"""

    def __init__(self, store: ModelCatalogStore) -> None:
        self._store = store

    async def _load_pair(
        self,
        model_id: str,
        *,
        expected_category: ModelCategory,
    ) -> tuple[ModelSnapshot, ProviderSnapshot] | None:
        model = await self._store.get_model(model_id)
        if model is None or model.status != ResourceStatus.ENABLED:
            return None
        if model.category != expected_category:
            return None
        provider = await self._store.get_provider(model.provider_id)
        if provider is None or provider.status != ResourceStatus.ENABLED:
            return None
        return model, provider

    async def _preload_models_and_providers(
        self,
        model_ids: Sequence[str],
        *,
        extra_models: Sequence[ModelSnapshot] = (),
    ) -> tuple[dict[str, ModelSnapshot], dict[str, ProviderSnapshot]]:
        """一次性批量加载候选模型与供应商，避免路由编排阶段产生 N+1 数据库往返。"""
        models_map = await self._store.get_models_by_ids(model_ids)
        for m in extra_models:
            models_map[m.id] = m
        provider_ids = [m.provider_id for m in models_map.values()]
        providers_map = await self._store.get_providers_by_ids(provider_ids)
        return models_map, providers_map

    @staticmethod
    def _pick_pair_from_maps(
        model_id: str,
        *,
        expected_category: ModelCategory,
        models_map: dict[str, ModelSnapshot],
        providers_map: dict[str, ProviderSnapshot],
    ) -> tuple[ModelSnapshot, ProviderSnapshot] | None:
        model = models_map.get(model_id)
        if model is None or model.status != ResourceStatus.ENABLED:
            return None
        if model.category != expected_category:
            return None
        provider = providers_map.get(model.provider_id)
        if provider is None or provider.status != ResourceStatus.ENABLED:
            return None
        return model, provider

    @staticmethod
    def _satisfies_hard_capabilities(
        model: ModelSnapshot,
        required: set[ModelCapability],
    ) -> bool:
        # REASONING 允许在降级时由 sanitizer 优雅剥离，但 VISION 与 TOOL_CALL 属于硬能力，不可丢失
        hard_caps = required - {ModelCapability.REASONING, ModelCapability.TEXT}
        return hard_caps.issubset(model.capabilities)

    async def build_chat_plan(
        self,
        *,
        target: str,
        estimated_input_tokens: int,
        required_capabilities: set[ModelCapability],
        explicit_fallbacks: Sequence[str],
        max_data_residency: DataResidency,
        prefer_tier: ModelTier | None = None,
        budget_soft_exceeded: bool = False,
    ) -> list[ResolvedCandidate]:
        route = await self._store.get_route_by_alias(target) if target.startswith("@") else None
        effective_residency = max_data_residency
        route_fallbacks: tuple[str, ...] = ()
        economy_model_id: str | None = None

        if route is not None:
            if route.status != ResourceStatus.ENABLED:
                raise AppError(
                    status_code=400,
                    code="MODEL_ROUTE_DISABLED",
                    title="模型路由别名已停用",
                    detail=f"路由别名 {target} 当前不可用",
                )
            primary_id = route.primary_model_id
            economy_model_id = route.economy_model_id
            route_fallbacks = route.fallback_model_ids
            # 取调用方与路由组中更严格的驻留等级
            if not route.max_data_residency.allows_target(effective_residency):
                effective_residency = route.max_data_residency
        else:
            primary_id = target

        primary_pair = await self._load_pair(primary_id, expected_category=ModelCategory.LLM)
        if primary_pair is None:
            raise AppError(
                status_code=404,
                code="MODEL_NOT_FOUND_OR_DISABLED",
                title="目标模型不存在或已停用",
                detail=f"无法加载可用的对话模型: {target}",
            )

        primary_model, primary_provider = primary_pair
        if not effective_residency.allows_target(primary_provider.data_residency):
            p_res = primary_provider.data_residency
            raise SovereigntyViolationError(
                f"主模型 {primary_model.display_name} 数据驻留域为 {p_res}，"
                f"超出本次请求允许的最高驻留边界 {effective_residency}"
            )

        siblings = await self._store.list_models_by_name(
            primary_model.model_name, ModelCategory.LLM
        )
        candidate_model_ids: list[str] = [
            mid
            for mid in (
                primary_model.vision_upgrade_model_id,
                primary_model.long_context_upgrade_model_id,
                economy_model_id,
                *route_fallbacks,
                *explicit_fallbacks,
            )
            if mid
        ]
        models_map, providers_map = await self._preload_models_and_providers(
            candidate_model_ids,
            extra_models=[primary_model, *siblings],
        )
        providers_map[primary_provider.id] = primary_provider

        plan: list[ResolvedCandidate] = []
        seen_ids: set[str] = set()

        def _try_append(
            m: ModelSnapshot,
            p: ProviderSnapshot,
            transition: str,
            reason: str | None,
            *,
            strict_caps: bool = True,
        ) -> bool:
            if m.id in seen_ids:
                return False
            if not effective_residency.allows_target(p.data_residency):
                return False
            if strict_caps and not self._satisfies_hard_capabilities(m, required_capabilities):
                return False
            seen_ids.add(m.id)
            plan.append(
                ResolvedCandidate(model=m, provider=p, transition=transition, reason=reason)
            )
            return True

        # --- 第 0 层：策略级主动升降级 ---
        if (
            ModelCapability.VISION in required_capabilities
            and ModelCapability.VISION not in primary_model.capabilities
            and primary_model.vision_upgrade_model_id
        ):
            up_pair = self._pick_pair_from_maps(
                primary_model.vision_upgrade_model_id,
                expected_category=ModelCategory.LLM,
                models_map=models_map,
                providers_map=providers_map,
            )
            if up_pair is not None:
                _try_append(up_pair[0], up_pair[1], "upgraded", "vision_capability_upgrade")

        watermark = int(primary_model.max_context_tokens * _CONTEXT_WATERMARK_RATIO)
        if estimated_input_tokens > watermark and primary_model.long_context_upgrade_model_id:
            long_pair = self._pick_pair_from_maps(
                primary_model.long_context_upgrade_model_id,
                expected_category=ModelCategory.LLM,
                models_map=models_map,
                providers_map=providers_map,
            )
            if long_pair is not None:
                _try_append(long_pair[0], long_pair[1], "upgraded", "context_window_upgrade")

        if (prefer_tier == ModelTier.ECONOMY or budget_soft_exceeded) and economy_model_id:
            eco_pair = self._pick_pair_from_maps(
                economy_model_id,
                expected_category=ModelCategory.LLM,
                models_map=models_map,
                providers_map=providers_map,
            )
            if eco_pair is not None:
                reason = (
                    "budget_soft_limit_degrade" if budget_soft_exceeded else "economy_tier_routing"
                )
                _try_append(eco_pair[0], eco_pair[1], "degraded", reason)

        # --- 主模型入列 ---
        _try_append(
            primary_model,
            primary_provider,
            "direct" if not plan else "degraded",
            None if not plan else "fallback_to_primary",
        )

        if not plan and not self._satisfies_hard_capabilities(primary_model, required_capabilities):
            raise AppError(
                status_code=400,
                code="MODEL_CAPABILITY_UNSUPPORTED",
                title="目标模型不支持当前请求所需能力",
                detail=f"模型 {primary_model.display_name} 缺少能力: "
                f"{sorted(c.value for c in required_capabilities - primary_model.capabilities)}",
            )

        # --- 第 2 层：同模型名跨供应商渠道自动容灾 ---
        for sib in siblings:
            if sib.id not in seen_ids:
                sib_provider = providers_map.get(sib.provider_id)
                if sib_provider is not None and sib_provider.status == ResourceStatus.ENABLED:
                    _try_append(
                        sib,
                        sib_provider,
                        "degraded",
                        "same_model_cross_provider_failover",
                    )

        # --- 第 3 层：异构备用模型降级链 ---
        for fb_id in (*route_fallbacks, *explicit_fallbacks):
            fb_pair = self._pick_pair_from_maps(
                fb_id,
                expected_category=ModelCategory.LLM,
                models_map=models_map,
                providers_map=providers_map,
            )
            if fb_pair is not None:
                _try_append(fb_pair[0], fb_pair[1], "degraded", "fallback_chain")

        if not plan:
            raise SovereigntyViolationError("无任何满足数据驻留与能力要求的可用候选模型")
        return plan

    async def build_category_plan(
        self,
        *,
        category: ModelCategory,
        target: str,
        explicit_fallbacks: Sequence[str] = (),
        max_data_residency: DataResidency = DataResidency.DOMESTIC,
    ) -> list[ResolvedCandidate]:
        """为任意非对话任务类别（重排/审核/STT/TTS/OCR/生图）构建带主权守卫与跨渠道容灾的执行计划。"""
        route = await self._store.get_route_by_alias(target) if target.startswith("@") else None
        effective_residency = max_data_residency
        route_fallbacks: tuple[str, ...] = ()

        if route is not None:
            if route.status != ResourceStatus.ENABLED:
                raise AppError(
                    status_code=400,
                    code="MODEL_ROUTE_DISABLED",
                    title="模型路由别名已停用",
                    detail=f"路由别名 {target} 当前不可用",
                )
            primary_id = route.primary_model_id
            route_fallbacks = route.fallback_model_ids
            if not route.max_data_residency.allows_target(effective_residency):
                effective_residency = route.max_data_residency
        else:
            primary_id = target

        primary_pair = await self._load_pair(primary_id, expected_category=category)
        if primary_pair is None:
            code = (
                "RERANK_MODEL_NOT_FOUND"
                if category == ModelCategory.RERANK
                else "MODEL_NOT_FOUND_OR_DISABLED"
            )
            raise AppError(
                status_code=404,
                code=code,
                title=f"{category.value} 模型不存在或已停用",
                detail=f"无法加载可用的 {category.value} 模型: {target}",
            )
        if not effective_residency.allows_target(primary_pair[1].data_residency):
            raise SovereigntyViolationError(
                f"模型 {primary_pair[0].display_name} 违反数据驻留边界 {effective_residency}"
            )

        siblings = await self._store.list_models_by_name(primary_pair[0].model_name, category)
        all_fb_ids = (*route_fallbacks, *explicit_fallbacks)
        models_map, providers_map = await self._preload_models_and_providers(
            all_fb_ids,
            extra_models=[primary_pair[0], *siblings],
        )
        providers_map[primary_pair[1].id] = primary_pair[1]

        plan = [ResolvedCandidate(model=primary_pair[0], provider=primary_pair[1])]
        seen = {primary_pair[0].id}

        for sib in siblings:
            if sib.id not in seen:
                sib_prov = providers_map.get(sib.provider_id)
                if (
                    sib_prov is not None
                    and sib_prov.status == ResourceStatus.ENABLED
                    and effective_residency.allows_target(sib_prov.data_residency)
                ):
                    seen.add(sib.id)
                    plan.append(
                        ResolvedCandidate(
                            model=sib,
                            provider=sib_prov,
                            transition="degraded",
                            reason="same_model_cross_provider_failover",
                        )
                    )

        for fb_id in all_fb_ids:
            if fb_id in seen:
                continue
            fb_pair = self._pick_pair_from_maps(
                fb_id,
                expected_category=category,
                models_map=models_map,
                providers_map=providers_map,
            )
            if fb_pair is not None and effective_residency.allows_target(fb_pair[1].data_residency):
                seen.add(fb_id)
                plan.append(
                    ResolvedCandidate(
                        model=fb_pair[0],
                        provider=fb_pair[1],
                        transition="degraded",
                        reason="fallback_chain",
                    )
                )
        return plan

    async def build_rerank_plan(
        self,
        *,
        target: str,
        explicit_fallbacks: Sequence[str],
        max_data_residency: DataResidency,
    ) -> list[ResolvedCandidate]:
        return await self.build_category_plan(
            category=ModelCategory.RERANK,
            target=target,
            explicit_fallbacks=explicit_fallbacks,
            max_data_residency=max_data_residency,
        )
