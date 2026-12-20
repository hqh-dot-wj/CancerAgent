"""本地轻量 Token 快速预估器（零外部词表网络加载，毫秒级完成）。

用途：
1. 调用前预估输入水位，超出当前模型窗口 85% 时提前触发“长窗口模型升级”；
2. 部分自建引擎或异常中断的流式响应未返回 usage 时，提供一致的兜底 Token 统计。
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence

from app.model_hub.domain.ir import (
    CanonicalMessage,
    ImagePart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
    ToolSpec,
)

# 经验系数：中文/日韩 CJK 约 0.7 token/char，ASCII 约 0.28 token/char，单图约 512 tokens
_PER_MESSAGE_OVERHEAD = 4
_DEFAULT_IMAGE_TOKENS = 512


def estimate_text_tokens(text: str) -> int:
    """混合 CJK 与 ASCII 启发式估算文本 Token 数。"""
    if not text:
        return 0
    cjk_count = 0
    ascii_count = 0
    other_count = 0
    for ch in text:
        code = ord(ch)
        if code <= 0x7F:
            ascii_count += 1
        elif 0x4E00 <= code <= 0x9FFF or 0x3000 <= code <= 0x30FF or 0xAC00 <= code <= 0xD7AF:
            cjk_count += 1
        else:
            other_count += 1

    approx = (cjk_count * 0.75) + (ascii_count * 0.28) + (other_count * 0.6)
    return max(1, math.ceil(approx))


def estimate_messages_tokens(
    messages: Sequence[CanonicalMessage],
    tools: Sequence[ToolSpec] = (),
) -> int:
    """预估完整对话上下文（含消息块与工具 JSON Schema 定义）的输入 Token 数。"""
    total = 2
    for msg in messages:
        total += _PER_MESSAGE_OVERHEAD
        for part in msg.parts:
            if isinstance(part, (TextPart, ThinkingPart)):
                total += estimate_text_tokens(part.text)
            elif isinstance(part, ImagePart):
                total += _DEFAULT_IMAGE_TOKENS
            elif isinstance(part, ToolCallPart):
                total += estimate_text_tokens(part.name) + estimate_text_tokens(part.arguments_json)
            elif isinstance(part, ToolResultPart):
                total += estimate_text_tokens(part.content) + 4

    for tool in tools:
        schema_str = json.dumps(tool.input_schema, ensure_ascii=False, separators=(",", ":"))
        total += (
            estimate_text_tokens(tool.name)
            + estimate_text_tokens(tool.description)
            + estimate_text_tokens(schema_str)
            + 8
        )
    return total
