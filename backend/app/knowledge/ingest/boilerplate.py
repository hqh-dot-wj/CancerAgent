"""公众号文章的样板文字（docs/design/knowledge-v1.md 第 5 节）：清洗时整行删掉。纯函数。

公众号文章另存成 md、html、pdf 时，会带上页面上的署名行和引导关注、阅读原文这类界面文字，
和正文无关，又会被短段合并并进第一节、最后一节。规则要保守：只认整行就是这些话的行，
句子里提到「阅读原文」「关注我们」的不删。行在比较前已做过 NFKC、压过空白（cleaning.py）。
"""

from __future__ import annotations

import re

__all__ = ["is_boilerplate"]

MAX_BOILERPLATE_CHARS = 80  # 样板行都很短；再长的行不看，免得慢的正则碰上长段落

_SPACES = re.compile(r"\s+")
# 去掉空白后整行比较：界面文字常被拆成几段、夹着空格（「微信扫一扫 关注该公众号」）
_COMPACT_PATTERNS = (
    # 点击上方蓝字关注我们、点击上方“蓝字”，关注我们、点击蓝色字体一键关注
    re.compile(
        r"点击(?:上方)?[「“\"]?蓝(?:色)?字(?:体)?[」”\"]?[,]?(?:一键)?关注(?:我们|公众号)?[!。~]*"
    ),
    re.compile(r"预览时标签不可点"),
    re.compile(r"微信扫一扫(?:关注该公众号|使用小程序)?|关注该公众号"),
    re.compile(r"(?:继续|向上)滑动看下一个"),
    re.compile(r"(?:轻触|点击)?阅读原文"),
    # 文末的操作栏：分享、收藏、点赞、在看……至少两个连在一起
    re.compile(r"(?:分享|收藏|点赞|在看|留言|听过){2,}"),
    re.compile(r".*轻点两下取消(?:赞|在看).*"),
)
_DATE = r"\d{4}(?:-\d{1,2}-\d{1,2}|年\d{1,2}月\d{1,2}日)(?: \d{1,2}:\d{2})?"
# 署名行：「原创 作者 公众号 2026-12-01 09:30 发表于上海」。要带「原创」开头或「发表于」结尾，
# 只有「名字 日期」的行不删
_BYLINE = re.compile(
    rf"原创 .{{1,40}}? {_DATE}(?: 发表于\S{{1,10}})?|.{{1,40}}? {_DATE} 发表于\S{{1,10}}"
)


def is_boilerplate(line: str) -> bool:
    """整行就是公众号的样板文字。"""
    if len(line) > MAX_BOILERPLATE_CHARS:
        return False
    compact = _SPACES.sub("", line)
    if any(pattern.fullmatch(compact) for pattern in _COMPACT_PATTERNS):
        return True
    return _BYLINE.fullmatch(_SPACES.sub(" ", line)) is not None
