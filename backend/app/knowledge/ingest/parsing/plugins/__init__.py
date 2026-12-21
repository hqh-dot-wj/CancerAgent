"""内置解析插件的集中注册：加一个插件就在这里加一行。导入 parsing 包时自动执行。"""

from app.knowledge.ingest.parsing.plugins.csv_table import CsvPlugin
from app.knowledge.ingest.parsing.plugins.docx import DocxPlugin
from app.knowledge.ingest.parsing.plugins.html import HtmlPlugin
from app.knowledge.ingest.parsing.plugins.image import ImagePlugin
from app.knowledge.ingest.parsing.plugins.markdown import MarkdownPlugin
from app.knowledge.ingest.parsing.plugins.pdf import PdfPlugin
from app.knowledge.ingest.parsing.plugins.pptx import PptxPlugin
from app.knowledge.ingest.parsing.plugins.text import TextPlugin
from app.knowledge.ingest.parsing.plugins.xlsx import XlsxPlugin
from app.knowledge.ingest.parsing.registry import register

register(TextPlugin())
register(CsvPlugin())
register(MarkdownPlugin())
register(HtmlPlugin())
register(DocxPlugin())
register(XlsxPlugin())
register(PptxPlugin())
register(PdfPlugin())
register(ImagePlugin())
