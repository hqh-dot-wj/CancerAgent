"""K1 解析：HTML 插件。"""

from __future__ import annotations

import pytest

from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.parsing import BlockKind, ParsedDocument, ParseError, ParseLimits
from app.knowledge.ingest.parsing.plugins.html import HtmlPlugin
from tests.helpers.knowledge_parsing_samples import data_uri, digest, figure_image

pytestmark = pytest.mark.unit

H, P, LI, CODE, TABLE, CAPTION = (
    BlockKind.HEADING,
    BlockKind.PARAGRAPH,
    BlockKind.LIST_ITEM,
    BlockKind.CODE,
    BlockKind.TABLE,
    BlockKind.CAPTION,
)

SAMPLE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>页面标题</title><style>p{color:red}</style></head>
<body>
<h1>安装 <small>指南</small></h1>
<p>先装依赖，<b>再</b>启动。<br>第二行</p>
<!-- 注释不是正文 -->
<script>var x = "脚本";</script>
<noscript>请开启脚本</noscript>
<template><p>模板</p></template>
<div>散落的文字<span>接在一起</span><p>段落里</p>尾巴</div>
<ul><li>第一项<ul><li>子项</li></ul></li><li><p>第二项</p></li></ul>
<table><caption>表一</caption>
<tr><th>参数</th><th>说明</th></tr>
<tr><td>a|b</td><td><table><tr><td>内层</td></tr></table></td></tr>
<tr><td></td><td> </td></tr>
</table>
<pre>  line1
    line2
</pre>
<figure><img src="a.png"><figcaption>图一 架构</figcaption></figure>
<h6>六级</h6>
<h7>不是标题</h7>
</body></html>
"""


def _parse(data: bytes, limits: ParseLimits | None = None) -> ParsedDocument:
    return HtmlPlugin().parse(data, filename="a.html", limits=limits or ParseLimits())


def test_html_maps_tags_to_blocks() -> None:
    doc = _parse(SAMPLE.encode())
    assert [(block.kind, block.text, block.level) for block in doc.blocks] == [
        (H, "安装 指南", 1),
        (P, "先装依赖，再启动。\n第二行", 0),
        (P, "散落的文字接在一起", 0),
        (P, "段落里", 0),
        (P, "尾巴", 0),
        (LI, "第一项", 0),
        (LI, "子项", 0),
        (LI, "第二项", 0),
        (CAPTION, "表一", 0),
        (TABLE, "| 参数 | 说明 |\n| --- | --- |\n| a\\|b | 内层 |", 0),
        (CODE, "  line1\n    line2", 0),
        (CAPTION, "图一 架构", 0),
        (H, "六级", 6),
        (P, "不是标题", 0),
    ]
    assert doc.page_count is None


def test_html_fragment_without_body() -> None:
    doc = _parse("<p>片段</p>零散文字".encode())
    assert [(block.kind, block.text) for block in doc.blocks] == [(P, "片段"), (P, "零散文字")]


def test_html_declared_charset_uses_superset() -> None:
    # 「镕」在 GBK 里、不在 GB2312 里：声明 gb2312 的页面要按 GB18030 解
    page = '<html><head><meta charset="gb2312"></head><body><p>朱镕基</p></body></html>'
    doc = _parse(page.encode("gb18030"))
    assert [block.text for block in doc.blocks] == ["朱镕基"]


def test_html_bom_wins_over_declared_charset() -> None:
    page = '<meta charset="gbk"><p>统一编码</p>'
    doc = _parse(page.encode("utf-8-sig"))
    assert [block.text for block in doc.blocks] == ["统一编码"]


def test_html_deep_nesting_does_not_recurse() -> None:
    depth = 3000
    doc = _parse(("<div>" * depth + "很深" + "</div>" * depth).encode())
    assert [block.text for block in doc.blocks] == ["很深"]


def test_html_matches_needs_text_with_tags() -> None:
    plugin = HtmlPlugin()
    assert plugin.matches(b"<!doctype html><p>x</p>")
    assert plugin.matches("<p>宽字符</p>".encode("utf-16"))
    assert not plugin.matches(b"plain text only")
    assert not plugin.matches(b"<\x00\x01binary")


def test_html_enforces_char_limit() -> None:
    with pytest.raises(ParseError) as error:
        _parse(("<p>" + "字" * 100 + "</p>").encode(), ParseLimits(max_chars=50))
    assert error.value.code is DocumentErrorCode.TEXT_TOO_LONG


def test_html_figures_are_noted_after_their_block() -> None:
    import base64
    import io

    from PIL import Image, ImageDraw

    from app.knowledge.ingest.parsing.ir import FigureSkip

    image = Image.new("RGB", (300, 200), "white")
    ImageDraw.Draw(image).ellipse((20, 20, 260, 180), outline="black", width=4)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    content = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
    # 1×1 透明 GIF：网页懒加载的占位图
    placeholder = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
    page = (
        f"<h1><img src='logo.png'>标题</h1><p>前文<img src='{content}'>后文</p>"
        f"<img data-src='https://x.example/real.png' src='{placeholder}'>"
        f"<table><tr><td><img src='{content}'></td><td>值</td></tr></table>"
        f"<p><img src='{placeholder}'></p><p><img src='data:image/png;base64,iVBORw0KGgoAAAAA'></p>"
    )
    doc = _parse(page.encode())
    assert [block.text for block in doc.blocks] == ["标题", "前文后文", "|  | 值 |\n| --- | --- |"]
    assert doc.figures is not None
    assert [(note.position, note.skip) for note in doc.figures] == [
        (1, FigureSkip.LINKED),
        (2, None),  # 段落里的图排在这个段落之后
        (2, FigureSkip.LINKED),  # 懒加载：真图地址在 data-src
        (3, None),  # 表格里的图排在整张表之后
        (3, FigureSkip.PLACEHOLDER),
        (3, FigureSkip.BROKEN),  # 截短的 PNG 解不开
    ]
    assert doc.figures[1].digest == doc.figures[3].digest


def test_html_keeps_figure_images_only_when_asked() -> None:
    chart, photo = figure_image(), figure_image(320, 240, color="seagreen")
    page = (
        f"<p>前文<img src='{data_uri(chart)}'></p><img src='https://x.example/a.png'>"
        f"<table><tr><td><img data-src='{data_uri(photo)}' src='x.gif'></td><td>值</td></tr>"
        f"</table><p><img src='{data_uri(chart)}'></p>"
    ).encode()
    plain = _parse(page)
    kept = _parse(page, ParseLimits(figure_keep=2))
    assert plain.figure_images == {}
    assert kept.blocks == plain.blocks
    assert kept.figures == plain.figures
    assert kept.figure_images == {digest(chart): chart, digest(photo): photo}
    assert list(kept.figure_images) == [digest(chart), digest(photo)]
    assert _parse(page, ParseLimits(figure_keep=1)).figure_images == {digest(chart): chart}
