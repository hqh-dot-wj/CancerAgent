"""在运行镜像里跑技能脚本（store-v1.md 8.2、8.3）：1 号进程才有的收尾，预装的文档处理库。

和 test_sandbox.py 一样直接和容器里的运行器说话，不经过 executor；
经过 executor 的在 tests/test_sandbox_packages.py，不用 Docker 的在 test_packaged_linux.py。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.script_frame import parse_script_frame
from tests.package_support import read_snapshot, skill_package
from tests.runner.helpers import Sandbox, make_request, request_line, run_in_sandbox

pytestmark = pytest.mark.sandbox

DOCUMENTS = """\
import io, json

import bs4, charset_normalizer, docx, jinja2, lxml.etree, markdown_it, openpyxl, pptx, pypdf
import xlsxwriter
from PIL import Image

picture = io.BytesIO()
Image.new("RGB", (8, 8), "white").save(picture, "PNG")
picture.seek(0)

document = docx.Document()
document.add_heading(jinja2.Template("{{ name }}周报").render(name="示例"), 1)
document.add_picture(picture)
document.save("report.docx")

deck = pptx.Presentation()
deck.slides.add_slide(deck.slide_layouts[0]).shapes.title.text = "标题"
deck.save("deck.pptx")

with xlsxwriter.Workbook("sheet.xlsx") as book:
    book.add_worksheet().write("A1", 42)

writer = pypdf.PdfWriter()
writer.add_blank_page(width=100, height=100)
writer.write("blank.pdf")

html = markdown_it.MarkdownIt().render("# 标题")
print(json.dumps({
    "docx": docx.Document("report.docx").paragraphs[0].text,
    "pptx": pptx.Presentation("deck.pptx").slides[0].shapes.title.text,
    "xlsx": openpyxl.load_workbook("sheet.xlsx").active["A1"].value,
    "pdf": len(pypdf.PdfReader("blank.pdf").pages),
    "html": bs4.BeautifulSoup(html, "lxml").h1.text,
    "xml": lxml.etree.fromstring("<a><b/></a>")[0].tag,
    "encoding": str(charset_normalizer.from_bytes("只是一段中文内容".encode("gb18030")).best()),
}))
"""

# 留下一个自己开了会话的后代，不停地重写一个文件：它逃出了进程组，只有 1 号进程清得掉。
# 没清掉就去读工作区的话，记下的大小和打包时的内容对不上
LEFTOVER = """\
import os, time

pid = os.fork()
if pid == 0:
    os.setsid()
    if os.fork():
        os._exit(0)
    size = 0
    while True:
        size = (size + 7919) % 200_000
        with open("busy.txt", "w") as stream:
            stream.write("x" * size)
os.waitpid(pid, 0)
while not os.path.exists("busy.txt"):
    time.sleep(0.01)
print("done")
"""


async def _run_script(sandbox: Sandbox, source: str) -> tuple[dict[str, Any], bytes]:
    package = skill_package({"run.py": source})
    fields = {"entry": "", "script": "scripts/run.py", "args": []}
    blocks = {"package": len(package), "workspace": 0}
    request = {**make_request(""), "kind": "script", **fields, "blocks": blocks}
    run = await run_in_sandbox(sandbox, request_line(request) + package)
    assert run.exit_code == 0, run.stderr
    frame, snapshot = parse_script_frame(run.stdout)
    assert frame is not None, run.stdout[:1000]
    assert frame["status"] == "succeeded", frame["error"]
    return dict(frame), snapshot


async def test_document_libraries(sandbox: Sandbox) -> None:
    frame, snapshot = await _run_script(sandbox, DOCUMENTS)
    assert frame["exit_code"] == 0, frame["stderr"]
    assert json.loads(frame["stdout"]["text"]) == {
        "docx": "示例周报",
        "pptx": "标题",
        "xlsx": 42,
        "pdf": 1,
        "html": "标题",
        "xml": "b",
        "encoding": "只是一段中文内容",
    }
    names = ["blank.pdf", "deck.pptx", "report.docx", "sheet.xlsx"]
    assert [item["path"] for item in frame["changes"]] == names
    assert sorted(read_snapshot(snapshot)) == names


async def test_leftover_processes_are_gone_before_the_workspace_is_read(sandbox: Sandbox) -> None:
    frame, snapshot = await _run_script(sandbox, LEFTOVER)
    assert (frame["stdout"]["text"], frame["exit_code"]) == ("done\n", 0)
    (change,) = frame["changes"]
    content = read_snapshot(snapshot)["busy.txt"]
    assert (change["path"], change["kind"]) == ("busy.txt", "added")
    assert content == b"x" * change["size"]
