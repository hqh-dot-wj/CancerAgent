"""K1 解析：Markdown 插件与共用的 markdown_table。"""

from __future__ import annotations

import pytest

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import BlockKind, ParsedDocument, ParseError, ParseLimits
from app.knowledge.ingest.parsing.ir import FigureSkip
from app.knowledge.ingest.parsing.plugins import markdown as markdown_module
from app.knowledge.ingest.parsing.plugins.markdown import MarkdownPlugin, markdown_table
from tests.helpers.knowledge_parsing_samples import data_uri, digest, figure_image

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


# 公众号懒加载占位图：data URI 里有空格、引号和成对的括号，解析器认不出是图片
PLACEHOLDER = (
    "![图片](data:image/svg+xml,%3C%3Fxml version='1.0' encoding='UTF-8'%3F%3E%3Csvg width='1px' "
    "height='1px'%3E%3Cg transform='translate(-249.000000, -126.000000)' fill='%23FFFFFF'%3E"
    "%3C/g%3E%3C/svg%3E)"
)


def test_data_uri_placeholder_images_leave_no_text() -> None:
    doc = _parse(f"# 前言\n\n上一段。\n\n{PLACEHOLDER}\n\n下一段。\n\n行内{PLACEHOLDER}文字。\n")
    assert [(block.kind, block.text) for block in doc.blocks] == [
        (H, "前言"),
        (P, "上一段。"),
        (P, "下一段。"),
        (P, "行内文字。"),
    ]


def test_data_uri_image_keeps_meaningful_alt_and_stops_at_line_end() -> None:
    # 有意义的替代文字留下；右括号没配上时只截到行尾，下一行照常解析
    doc = _parse("![部署架构](data:image/png;base64,iVBORw0KGgo(未闭合\n下一行正文。\n")
    assert [block.text for block in doc.blocks] == ["部署架构\n下一行正文。"]


@pytest.mark.parametrize("alt", ["图片", "Image", " 截图 ", "image-20240301.png", "IMG_01.JPG", ""])
def test_generic_alt_text_is_dropped(alt: str) -> None:
    assert markdown_module.alt_text(alt) == ""
    doc = _parse(f"见下图：![{alt}](https://example.com/a.png)\n")
    assert [block.text for block in doc.blocks] == ["见下图："]


def test_meaningful_alt_text_is_kept() -> None:
    assert markdown_module.alt_text(" 环境变量  配置 ") == "环境变量 配置"
    assert markdown_module.alt_text("图1 发文流程") == "图1 发文流程"


def _png_uri() -> str:
    import base64
    import io

    from PIL import Image, ImageDraw

    image = Image.new("RGB", (300, 200), "white")
    ImageDraw.Draw(image).rectangle((20, 20, 200, 150), outline="black", width=4)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def test_figures_are_noted_after_their_block() -> None:
    source = (
        f"# 标题\n\n段落一 ![架构]({_png_uri()})\n\n![](https://x.example/a.png)\n\n"
        "| a | b |\n| --- | --- |\n| ![](https://x.example/c.png) | d |\n\n"
        f'<img data-src="https://x.example/d.png" src="{PLACEHOLDER[len("![图片](") : -1]}">\n\n'
        f"{PLACEHOLDER}\n\n行内<img src='e.png'>文字\n"
    )
    doc = _parse(source)
    assert [block.text for block in doc.blocks] == [
        "标题",
        "段落一 架构",
        "| a | b |\n| --- | --- |\n|  | d |",
        "行内文字",
    ]
    assert doc.figures is not None
    assert [(note.position, note.page, note.skip) for note in doc.figures] == [
        (2, None, None),
        (2, None, FigureSkip.LINKED),
        (3, None, FigureSkip.LINKED),  # 表格里的图排在整张表之后
        (3, None, FigureSkip.LINKED),  # 懒加载：真图地址在 data-src
        (3, None, FigureSkip.PLACEHOLDER),
        (4, None, FigureSkip.LINKED),
    ]
    assert doc.figures[0].digest is not None


def test_image_syntax_inside_code_is_neither_counted_nor_changed() -> None:
    code = "![x](data:image/png;base64,AAAA (1))"
    doc = _parse(f"```\n{code}\n```\n")
    assert [(block.kind, block.text) for block in doc.blocks] == [(CODE, code)]
    assert doc.figures == ()


def test_alt_with_brackets_still_parses_as_image() -> None:
    doc = _parse(f"![a[b\\c]({_png_uri()})\n")
    assert [block.text for block in doc.blocks] == ["abc"]
    assert doc.figures is not None
    assert [note.skip for note in doc.figures] == [None]


def test_figure_images_are_kept_only_when_asked() -> None:
    chart, photo = figure_image(), figure_image(320, 240, color="seagreen")
    source = (
        f"# 标题\n\n![架构]({data_uri(chart)})\n\n![](https://x.example/a.png)\n\n"
        f"<img src='{data_uri(photo)}'>\n\n段落 ![再次]({data_uri(chart)})\n\n"
        f"![图标]({data_uri(figure_image(24, 24))})\n"  # 小图标：不留字节
    )
    plain = _parse(source)
    kept = _parse(source, ParseLimits(figure_keep=5))
    assert plain.figure_images == {}
    assert kept.blocks == plain.blocks  # 留字节不改变块和登记结果
    assert kept.figures == plain.figures
    assert kept.figures is not None
    assert [note.digest for note in kept.figures if note.skip is None] == [
        digest(chart),
        digest(photo),
        digest(chart),
    ]
    assert kept.figure_images == {digest(chart): chart, digest(photo): photo}
    assert list(kept.figure_images) == [digest(chart), digest(photo)]
    assert _parse(source, ParseLimits(figure_keep=1)).figure_images == {digest(chart): chart}
