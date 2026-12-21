"""向量化输入与段落哈希。

分块算 content_sha、向量化拼输入、重排拼文档，都只能用 embed_text；
段落的 content_sha 只能用 paragraph_sha。
"""

from __future__ import annotations

from collections.abc import Sequence

from app.core.utils import sha256_hex
from app.knowledge.text.normalize import fold

TITLE_SEPARATOR = " > "


def embed_text(title_path: Sequence[str], content: str) -> str:
    """有标题时为「标题 > 子标题」换行接正文；没有标题时只用正文。"""
    titles = [title for title in title_path if title]
    if not titles:
        return content
    return TITLE_SEPARATOR.join(titles) + "\n" + content


def paragraph_sha(content: str) -> str:
    """段落正文规范化后的 sha256：评测用例靠它在重建后重新找到期望段落。

    只看正文、不看标题路径，空白与全半角差异不影响结果。
    """
    return sha256_hex(fold(content))
