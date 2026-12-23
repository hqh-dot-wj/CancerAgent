"""第一道脱敏（docs/design/executor-v1.md 第 7 节）：executor 返回前对整个响应再过一遍（frame.py）。

实现在 runner/redact.py，只用标准库：运行器在沙箱里截断之前用同一份，两边的结果一致。
规则和样例在 docs/api/executor-fixtures/；平台侧的第二道由 backend 照同一组样例另写，不共享代码。
"""

from __future__ import annotations

from collections.abc import Mapping

from runner.redact import MARKER, MIN_VARIANT_LENGTH, NO_REDACTION, Redactor, variants

__all__ = [
    "MARKER",
    "MIN_VARIANT_LENGTH",
    "NO_REDACTION",
    "Redactor",
    "execution_redactor",
    "variants",
]


def execution_redactor(secrets: Mapping[str, str], token: str | None = None) -> Redactor:
    """一次执行的名单：这次的全部密钥值，声明了域名的执行再加上出网令牌。"""
    values = list(secrets.values())
    if token is not None:
        values.append(token)
    return Redactor(values)
