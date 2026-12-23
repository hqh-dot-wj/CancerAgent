"""在说明文字里找东西用的正则（docs/design/store-v1.md 4.6）。"""

from __future__ import annotations

import re


def compile_text(pattern: str, flags: re.RegexFlag = re.IGNORECASE) -> re.Pattern[str]:
    r"""其中的 \b 只看英文字母、数字和下划线。

    默认的 \b 把汉字也算进单词里，「先运行pip install」这样中英文紧挨着写的就匹配不到。
    """
    return re.compile(pattern.replace(r"\b", r"(?a:\b)"), flags)
