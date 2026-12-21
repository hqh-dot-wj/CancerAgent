"""内置供应商预设：推荐模型跟着厂商的主线走，不留已下线的型号。"""

from __future__ import annotations

import pytest

from app.model_hub.catalog.presets import get_preset
from app.model_hub.domain.enums import ModelCapability, ModelCategory

pytestmark = pytest.mark.unit

# 百炼 2026-10-10 下线的视觉模型
_RETIRED_QWEN = {"qwen-vl-max", "qwen-vl-plus"}


def test_qwen_chat_templates_are_current_and_can_see_images() -> None:
    preset = get_preset("qwen")
    assert preset is not None
    chat = [t for t in preset.recommended_models if t.category == ModelCategory.LLM]

    assert [t.model_name for t in chat] == ["qwen4-max", "qwen3.7-plus", "qwen3.8-flash"]
    assert not _RETIRED_QWEN & {t.model_name for t in preset.recommended_models}
    # 知识库的视觉模型下拉按 vision 能力筛：从推荐里建的对话模型都要能选上
    assert all(ModelCapability.VISION in t.capabilities for t in chat)
    assert all(ModelCapability.REASONING in t.capabilities for t in chat)
