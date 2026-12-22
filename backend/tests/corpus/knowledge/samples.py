"""五份合成样本：研报式 PDF、带截图的 Word、带图片的 PPT、PPT 导出的 PDF、
带懒加载占位图的公众号 md。

每个样本给出文件名、字节和嵌进去的图片（名字 → 原始字节）：录下的视觉模型回包按名字对应，
测试里换成图片的 sha256。文字和机构名都是编的。
"""

from __future__ import annotations

import base64
import io
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import docx
from docx.shared import Inches as DocxInches
from pptx import Presentation
from pptx.util import Inches

from tests.corpus.knowledge import images
from tests.corpus.knowledge.pdf import SLIDE_SIZE, PdfImage, PdfPage, cjk_pdf

__all__ = ["SAMPLES", "SampleDocument"]


@dataclass(frozen=True, slots=True)
class SampleDocument:
    filename: str
    data: bytes
    images: Mapping[str, bytes] = field(default_factory=dict)


def _saved(document: Any) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


# ---------------------------------------------------------------- 研报式 PDF

REPORT_HEADER = "示例证券研究所 | 公司深度报告"
REPORT_WATERMARK = "www.example-research.cn"
_REPORT_PAGE_COUNT = 5
# 第 4 页是扫描页（没有文本层），文字从 OCR 回包来；水印在第 1、2 页正文中间，第 4 页由 OCR 认出
_REPORT_BODIES: dict[int, list[str]] = {
    1: [
        "示例医疗（000000.SZ）：软镜国产替代的领跑者",
        "一、公司概况",
        "示例医疗成立于 2008 年，主营内窥镜等医疗器械的研发、生产和销售，产品覆盖软镜、硬镜和配套",
        "耗材。2025 年公司实现营业收入 42.8 亿元，同比增长 23.1%；"
        "归母净利润 9.6 亿元，同比增长 27.4%。",
        REPORT_WATERMARK,
        "1.1 业务结构",
        "软镜业务收入 21.5 亿元，占比 50.2%；硬镜业务收入 14.1 亿元，占比 32.9%；"
        "耗材及服务收入 7.2 亿元，",
        "占比 16.9%。软镜毛利率 71.3%，高于硬镜的 64.8%。",
    ],
    2: [
        "二、行业分析",
        "国内内窥镜市场规模约 230 亿元，2020—2025 年复合增速约 15%，"
        "国产化率不足 20%，进口替代空间大。",
        REPORT_WATERMARK,
        "2.1 竞争格局",
        "海外龙头合计占据软镜市场约 90% 的份额；"
        "硬镜领域国产厂商已在多个省份的集采中中标，份额快速提升。",
        "随着分级诊疗推进，基层医院的采购需求持续释放，带动中低端产品放量。",
    ],
    3: ["图 1：公司营业收入及增速（亿元）", "资料来源：公司公告，示例证券研究所"],
    5: [
        "风险提示",
        "集采降价幅度超预期；新产品注册进度不及预期；海外市场拓展不及预期。",
        "免责声明",
        "本报告仅供示例证券研究所的客户使用。本报告所载的资料、意见及推测仅反映本所于发布本报告当日的判断，",
        "不构成任何投资建议。",
    ],
}


def _report_footer(page: int) -> str:
    return f"请务必阅读正文之后的免责声明部分  第 {page} 页 / 共 {_REPORT_PAGE_COUNT} 页"


def research_report() -> SampleDocument:
    chart = images.encoded(images.bar_chart([120, 150, 190]), "JPEG")
    brand = images.encoded(images.logo((160, 40), color="darkred"), "JPEG")
    header_logo = PdfImage(brand, 160, 40, (440, 805, 100, 25))
    pages: list[PdfPage] = []
    for number in range(1, _REPORT_PAGE_COUNT + 1):
        body = _REPORT_BODIES.get(number)
        if body is None:
            pages.append(PdfPage(None))
            continue
        on_page = [header_logo]
        if number == 3:
            on_page.append(PdfImage(chart, 480, 320, (60, 380, 480, 320)))
        pages.append(PdfPage([REPORT_HEADER, *body, _report_footer(number)], on_page))
    return SampleDocument("示例医疗深度报告.pdf", cjk_pdf(pages), {"revenue_chart": chart})


# ---------------------------------------------------------------- 带截图的 Word


def _approval_table(document: Any) -> None:
    rows = [
        ("金额范围", "审批人"),
        ("5000 元以下", "部门负责人"),
        ("5000—20000 元", "部门负责人、财务经理"),
        ("20000 元以上", "部门负责人、财务经理、总经理"),
    ]
    table = document.add_table(rows=len(rows), cols=2)
    for row, values in zip(table.rows, rows, strict=True):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value


def word_manual() -> SampleDocument:
    form = images.encoded(images.screenshot())
    claims = images.encoded(images.screenshot(accent="seagreen", rows=3))
    flow = images.encoded(images.flow_diagram())
    line = images.encoded(images.divider())
    document = docx.Document()
    document.add_heading("一、总则", level=1)
    document.add_paragraph(
        "为规范公司费用报销管理、提高报销效率，根据公司财务管理制度制定本手册。本手册适用于公司全体"
        "正式员工、试用期员工和实习生发生的差旅费、交通费、业务招待费等日常费用。"
    )
    document.add_paragraph(
        "报销单据须在费用发生后 30 天内提交，逾期提交的需部门负责人书面说明原因。"
    )
    document.add_picture(io.BytesIO(line), width=DocxInches(6))
    document.add_heading("二、报销流程", level=1)
    document.add_paragraph("按以下步骤办理。")
    document.add_heading("2.1 提交申请", level=2)
    document.add_paragraph(
        "登录报销系统，在首页点击「新建报销单」，选择费用类型，填写金额、发生日期和事由，"
        "上传发票照片后提交。"
    )
    document.add_picture(io.BytesIO(form), width=DocxInches(5))
    document.add_paragraph("图 1 新建报销单页面", style="Caption")
    document.add_paragraph("提交后可在「我的报销」里查看审批进度。")
    document.add_picture(io.BytesIO(claims), width=DocxInches(5))
    document.add_heading("2.2 审批", level=2)
    document.add_paragraph("报销单按金额分级审批，审批流程见下图，各级审批人见下表。")
    document.add_picture(io.BytesIO(flow), width=DocxInches(6))
    _approval_table(document)
    document.add_paragraph("注：金额单位为元。")
    document.add_heading("2.3 打款", level=2)
    paragraph = document.add_paragraph(
        "审批通过后，财务部每周三统一打款到员工工资卡，打款结果以短信通知。"
    )
    paragraph.add_run().add_picture(io.BytesIO(images.encoded(images.logo((24, 24)))))
    document.add_picture(io.BytesIO(line), width=DocxInches(6))
    document.add_heading("三、常见问题", level=1)
    document.add_paragraph(
        "发票抬头写错了怎么办？需要联系开票方重新开具，原发票作废后不能再次用于报销。"
    )
    document.add_picture(io.BytesIO(images.encoded(images.blank())))
    named = {"new_claim_form": form, "claim_list": claims, "approval_flow": flow}
    return SampleDocument("费用报销操作手册.docx", _saved(document), named)


# ---------------------------------------------------------------- 带图片的 PPT

_TITLE_SLIDE, _TITLE_AND_CONTENT, _TITLE_ONLY = 0, 1, 5  # 默认模板里的版式序号


def _slide(presentation: Any, layout: int, title: str, body: str | None = None) -> Any:
    slide = presentation.slides.add_slide(presentation.slide_layouts[layout])
    slide.shapes.title.text = title
    if body is not None:
        slide.placeholders[1].text = body
    return slide


def _picture(slide: Any, data: bytes, left: float, top: float, width: float) -> None:
    slide.shapes.add_picture(io.BytesIO(data), Inches(left), Inches(top), width=Inches(width))


def slides() -> SampleDocument:
    brand = images.encoded(images.logo())
    roadmap = images.encoded(images.flow_diagram())
    growth = images.encoded(images.bar_chart([60, 90, 120, 170], color="seagreen"))
    background = images.encoded(images.texture())
    presentation = Presentation()
    deck = [
        _slide(presentation, _TITLE_SLIDE, "2026 年度产品规划", "示例科技 产品部"),
        _slide(
            presentation,
            _TITLE_AND_CONTENT,
            "产品路线图",
            "Q1：发布移动端 3.0\nQ2：上线智能客服\nQ3：开放 API 平台\nQ4：推出海外版本",
        ),
        _slide(presentation, _TITLE_ONLY, "用户增长"),
        _slide(
            presentation,
            _TITLE_AND_CONTENT,
            "团队介绍",
            "研发中心 120 人，产品与设计 35 人，分布在北京、杭州两地。",
        ),
    ]
    _picture(deck[1], roadmap, 1, 4.5, 8)
    _picture(deck[2], growth, 1.5, 1.6, 7)
    source = deck[2].shapes.add_textbox(Inches(1.5), Inches(6.6), Inches(7), Inches(0.5))
    source.text_frame.text = "数据来源：内部统计，月活跃用户单位为万"
    _picture(deck[3], background, 6, 4, 3)
    for slide in deck:
        _picture(slide, brand, 9, 0.2, 0.8)
    thanks = _slide(presentation, _TITLE_ONLY, "谢谢")
    _picture(thanks, images.encoded(images.logo((24, 24))), 4.8, 4, 0.3)
    named = {"roadmap": roadmap, "growth_chart": growth, "background": background}
    return SampleDocument("产品规划.pptx", _saved(presentation), named)


# ---------------------------------------------------------------- PPT 导出的 PDF

DECK_HEADER = "示例咨询 | 智能手表行业洞察"
# 16:9 横版，每页一张幻灯片：内容页最上面是母版页眉，下面一行是页标题；第 2 页是章节扉页，
# 文字是图片（没有文本层），从 OCR 回包来；第 4 页带一张柱状图
_DECK_PAGES: dict[int, list[str]] = {
    1: ["2026 年智能手表行业洞察", "示例咨询研究院 2026 年 7 月"],
    3: [
        DECK_HEADER,
        "全球出货量",
        "2025 年出货规模",
        "全球智能手表出货量约 1.9 亿台，同比增长 8%；其中儿童手表约占三成。",
    ],
    4: [
        DECK_HEADER,
        "价格带分布",
        "千元以下机型贡献六成销量，三千元以上的旗舰机型增长最快。",
    ],
    5: [
        DECK_HEADER,
        "下一个增长点在哪里？",
        "健康监测：血压、血糖等无创监测功能进入临床验证阶段。",
        "家庭用户：定位、跌倒检测带动老人和儿童的第二块手表。",
    ],
    6: [
        DECK_HEADER,
        "竞争格局",
        "头部五家品牌合计约占七成份额，国产品牌在儿童手表和运动手表两个细分市场领先。",
    ],
}
_DECK_PAGE_COUNT = 6


def slide_pdf() -> SampleDocument:
    chart = images.encoded(images.bar_chart([180, 90, 40], color="slateblue"), "JPEG")
    pages: list[PdfPage] = []
    for number in range(1, _DECK_PAGE_COUNT + 1):
        lines = _DECK_PAGES.get(number)
        on_page = [PdfImage(chart, 480, 320, (240, 60, 480, 320))] if number == 4 else []
        pages.append(PdfPage(lines, on_page))
    data = cjk_pdf(pages, size=SLIDE_SIZE)
    return SampleDocument("智能手表行业洞察.pdf", data, {"price_chart": chart})


# ---------------------------------------------------------------- 公众号文章另存的 md

# 公众号的懒加载占位图：1px 的 SVG（URL 编码）和 1×1 的 GIF
_SVG_PLACEHOLDER = (
    "data:image/svg+xml,%3C%3Fxml version='1.0' encoding='UTF-8'%3F%3E%3Csvg width='1px' "
    "height='1px' viewBox='0 0 1 1' version='1.1' xmlns='http://www.w3.org/2000/svg' "
    "xmlns:xlink='http://www.w3.org/1999/xlink'%3E%3Ctitle%3E%3C/title%3E%3Cg stroke='none' "
    "stroke-width='1' fill='none' fill-rule='evenodd' fill-opacity='0'%3E%3Cg "
    "transform='translate(-249.000000, -126.000000)' fill='%23FFFFFF'%3E%3Crect x='249' "
    "y='126' width='1' height='1'%3E%3C/rect%3E%3C/g%3E%3C/g%3E%3C/svg%3E"
)
_GIF_PLACEHOLDER = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
_ARTICLE = """# 三步搞定报销：新版费用系统上线啦

原创 示例科技 示例科技服务号 2026-12-01 09:30 发表于上海

![]({svg})

点击上方蓝字关注我们

## 一、为什么要换系统

旧系统只能在电脑上使用，发票要打印后贴在报销单上交给财务，一笔报销平均要 5 个工作日才能到账。
新系统支持手机提交、拍照识别发票，审批人在手机上就能处理。

<img data-src="https://mmbiz.qpic.cn/mmbiz_png/AbCdEf123/640?wx_fmt=png" src="{gif}" />

## 二、怎么用

打开企业微信，进入「工作台 → 费用报销」，按下面的截图操作：

![图片]({screenshot})

1. 拍照上传发票，系统自动识别金额和日期；
2. 选择费用类型，补充事由；
3. 提交后在「我的报销」里查看进度。

![](https://mmbiz.qpic.cn/mmbiz_jpg/XyZ789/640?wx_fmt=jpeg)

## 三、常见问题

**问：电子发票可以直接上传吗？**

答：可以。PDF 格式的电子发票直接上传即可，系统会自动校验发票真伪和是否重复报销。

预览时标签不可点

微信扫一扫
关注该公众号

继续滑动看下一个

轻触阅读原文
"""


def wechat_article() -> SampleDocument:
    shot = images.encoded(images.screenshot(accent="mediumseagreen", rows=2))
    uri = "data:image/png;base64," + base64.b64encode(shot).decode("ascii")
    text = _ARTICLE.format(svg=_SVG_PLACEHOLDER, gif=_GIF_PLACEHOLDER, screenshot=uri)
    return SampleDocument("新版费用系统上线.md", text.encode("utf-8"), {"app_home": shot})


# 目录名 → 生成函数；每个目录里有 expect.yaml，有回包时还有 ocr.json、vision.json
SAMPLES: dict[str, Callable[[], SampleDocument]] = {
    "research_report": research_report,
    "word_manual": word_manual,
    "slides": slides,
    "slide_pdf": slide_pdf,
    "wechat_article": wechat_article,
}
