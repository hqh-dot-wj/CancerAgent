"""多维费用核算器（支持四维 Token 阶梯单价 + 音频秒数/字符/页数/图像张数等非 Token 计量单价）。"""

from __future__ import annotations

from app.model_hub.domain.ir import TokenUsage
from app.model_hub.domain.snapshots import ModelPricingSpec

__all__ = ["ModelPricingSpec", "calculate_cost_cny"]


def calculate_cost_cny(usage: TokenUsage, pricing: ModelPricingSpec) -> float:
    """核算单次调用的人民币费用（同时叠加 Token 消耗与非 Token 多模态计量消耗，保留 6 位小数）。"""
    uncached_input = max(0, usage.input_tokens - usage.cached_input_tokens)
    cached_rate = (
        pricing.cached_input_per_1m_cny
        if pricing.cached_input_per_1m_cny is not None
        else pricing.input_per_1m_cny
    )
    reasoning_rate = (
        pricing.reasoning_per_1m_cny
        if pricing.reasoning_per_1m_cny is not None
        else pricing.output_per_1m_cny
    )

    token_cost = (
        (uncached_input * pricing.input_per_1m_cny)
        + (usage.cached_input_tokens * cached_rate)
        + (usage.output_tokens * pricing.output_per_1m_cny)
        + (usage.reasoning_tokens * reasoning_rate)
    ) / 1_000_000.0

    unit_cost = 0.0
    if usage.unit_quantity > 0 and pricing.unit_price_cny > 0:
        scale = max(pricing.unit_scale, 1e-6)
        unit_cost = (usage.unit_quantity / scale) * pricing.unit_price_cny

    return round(max(0.0, token_cost + unit_cost), 6)
