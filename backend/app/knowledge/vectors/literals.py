"""pgvector 文本格式的向量字面量，如 [0.1,0.2]。

不用 pgvector.psycopg 的 register_vector：它每调一次泄漏 8 个类。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

__all__ = ["vector_literal"]

_FORMAT = ".8g"


def vector_literal(values: Sequence[float]) -> str:
    """每个分量写成 format(x, ".8g")；NaN、无穷大 pgvector 不收，提前报错。"""
    if not values:
        raise ValueError("向量不能为空")
    parts: list[str] = []
    for value in values:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("向量含 NaN 或无穷大")
        parts.append(format(number, _FORMAT))
    return "[" + ",".join(parts) + "]"
