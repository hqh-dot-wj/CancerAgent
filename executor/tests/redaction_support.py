"""脱敏测试的公共件：共用的样例文件、一眼能看出是测试值的假密钥、截断处的片段检查。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# docs/api/executor-fixtures/：executor 和 backend 各写一份实现，照这组样例测（第 7 节）。
# 在 Linux 容器里跑时，把仓库的 docs 挂到 /docs（tests 的上两级是 /）
FIXTURES = (
    Path(__file__).resolve().parents[2] / "docs" / "api" / "executor-fixtures" / "redaction.json"
)

SECRET = "test-secret-value-01"
OTHER_SECRET = "test-secret-value-02"
# 截断处的测试用长一点的值：前一半就有十几个字符，露出来一眼就能看到
LONG_SECRET = "test-secret-value-long-0123456789"
# 截断处不能露出超过这么多个字符的片段（短于这个长度的写法本来就不脱敏）
FRAGMENT_MAX_CHARS = 8


def load_fixtures() -> dict[str, Any]:
    data = json.loads(FIXTURES.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def longest_fragment(text: str, secret: str) -> int:
    """secret 的子串在 text 里出现的最长的字符数。"""
    for size in range(len(secret), 0, -1):
        pieces = {secret[start : start + size] for start in range(len(secret) - size + 1)}
        if any(piece in text for piece in pieces):
            return size
    return 0
