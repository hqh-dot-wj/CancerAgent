"""K1 解析：Markdown 插件与共用的 markdown_table。"""

from __future__ import annotations

import pytest

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import BlockKind, ParsedDocument, ParseError, ParseLimits
from app.knowledge.ingest.parsing.plugins import markdown as markdown_module
from app.knowledge.ingest.parsing.plugins.markdown import MarkdownPlugin, markdown_table

pytestmark = pytest.mark.unit

H, P, LI, CODE, TABLE = (
    BlockKind.HEADING,
    BlockKind.PARAGRAPH,
    BlockKind.LIST_ITEM,
    BlockKind.CODE,
    BlockKind.TABLE,
)

SAMPLE = """---
title: 安装指南
---
# 安装

先装依赖，**再**启动 `worker`。
第二行 ![架构图](a.png) [链接](http://x) <span>内联</span>

## 步骤

- 第一步
- 第二步
  - 子步骤

1. 有序项

```bash
pip install x
```

    缩进代码

| 参数 | 说明 |
| --- | --- |
| a\\|b | |

<div align="center">居中 <b>文字</b><script>alert(1)</script></div>

> 引用的话
"""


def _parse(text: str, limits: ParseLimits | None = None) -> ParsedDocument:
    return MarkdownPlugin().parse(text.encode(), filename="a.md", limits=limits or ParseLimits())


def test_markdown_blocks_follow_token_stream() -> None:
    doc = _parse(SAMPLE)
    assert [(block.kind, block.text, block.level) for block in doc.blocks] == [
        (H, "安装", 1),
        (P, "先装依赖，再启动 worker。\n第二行 架构图 链接 内联", 0),
        (H, "步骤", 2),
        (LI, "第一步", 0),
        (LI, "第二步", 0),
        (LI, "子步骤", 0),
        (LI, "有序项", 0),
        (CODE, "pip install x", 0),
        (CODE, "缩进代码", 0),
        (TABLE, "| 参数 | 说明 |\n| --- | --- |\n| a\\|b |  |", 0),
        (P, "居中 文字", 0),
        (P, "引用的话", 0),
    ]
    assert doc.page_count is None
    assert all(block.page is None for block in doc.blocks)


def test_markdown_keeps_leading_rule_without_front_matter() -> None:
    doc = _parse("---\n\n正文\n")
    assert [block.text for block in doc.blocks] == ["正文"]


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "gbk"])
def test_markdown_decodes_like_plain_text(encoding: str) -> None:
    data = "# 安装指南\r\n\r\n先安装依赖，再启动服务。".encode(encoding)
    plugin = MarkdownPlugin()
    assert plugin.matches(data[:8192])
    doc = plugin.parse(data, filename="a.md", limits=ParseLimits())
    assert [(block.kind, block.text) for block in doc.blocks] == [
        (H, "安装指南"),
        (P, "先安装依赖，再启动服务。"),
    ]


def test_markdown_rejects_binary_head() -> None:
    assert not MarkdownPlugin().matches(b"\x00\x01\x02")


def test_markdown_enforces_char_limit() -> None:
    with pytest.raises(ParseError) as error:
        _parse("字" * 50, ParseLimits(max_chars=10))
    assert error.value.code is DocumentErrorCode.TEXT_TOO_LONG


def test_markdown_library_error_becomes_parse_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        def parse(self, text: str) -> list[object]:
            raise RuntimeError("内部细节 /secret/path")

    monkeypatch.setattr(markdown_module, "_PARSER", Broken())
    with pytest.raises(ParseError) as error:
        _parse("# 标题")
    assert error.value.code is DocumentErrorCode.PARSE_FAILED
    assert "secret" not in error.value.detail
    assert isinstance(error.value.__cause__, RuntimeError)


def test_markdown_table_pads_escapes_and_squashes() -> None:
    assert markdown_table([["a", "b|c"], ["1\n2"]]) == "| a | b\\|c |\n| --- | --- |\n| 1 2 |  |"
    assert markdown_table([["只有表头"]]) == "| 只有表头 |\n| --- |"
    assert markdown_table([]) == ""
    assert markdown_table([[]]) == ""
