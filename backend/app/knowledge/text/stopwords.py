"""停用词：只收虚词和疑问词。索引和查询用同一份，改动要加 ANALYZER_VERSION。"""

from __future__ import annotations

_CHINESE = (
    "的 了 着 过 和 与 及 或 而 并 且 但 也 都 就 才 又 还 很 太 更 最 是 在 有 为 以 于 之 其 此 "
    "这 那 这个 那个 这些 那些 这里 那里 这样 那样 把 被 让 给 对 从 向 往 由 将 等 等等 吗 呢 吧 "
    "啊 呀 哦 嗯 么 个 们 地 得 所 该 各 每 某 如果 因为 所以 但是 而且 或者 以及 并且 然后 "
    "怎么 怎样 如何 什么 哪 哪些 哪个 哪里 为什么 是否 能否 可以 请问"
)
_ENGLISH = (
    "a an the of to in on at by for from with without as is are was were be been being am "
    "and or but not no nor so if then than that this these those it its it's i you he she we "
    "they me him her us them my your his our their do does did doing have has had having "
    "will would shall should can could may might must what which who whom whose when where "
    "why how there here into onto over under about"
)

STOPWORDS: frozenset[str] = frozenset((_CHINESE + " " + _ENGLISH).split())
