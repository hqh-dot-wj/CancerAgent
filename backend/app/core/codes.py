"""机器可读的错误码、问题码的枚举基类。"""

from __future__ import annotations

from enum import StrEnum


class CodeEnum(StrEnum):
    """成员值就是成员名（大写加下划线），成员一律写成 auto()。

    不直接写字符串：码名里带 TOKEN、SECRET 时，ruff 的 S105 会误报成硬编码的密钥。
    """

    @staticmethod
    def _generate_next_value_(name: str, start: int, count: int, last_values: list[str]) -> str:
        return name
