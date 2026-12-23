"""第四项，恶意启发式（docs/design/store-v1.md 4.6）：GuardDog 的源码规则。

GuardDog 3.2.0，Apache-2.0，https://github.com/DataDog/guarddog/tree/v3.2.0
命令：guarddog pypi scan <目录> --output-format json

- 扫本地目录时只跑源码规则（YARA），不跑要联网的元数据规则；它自己用 Landlock 关掉网络、把文件系统
  限成只读扫描目录，内核不支持时直接报错退出，所以这里不加 --no-sandbox。
- 但它一启动就会去更新「热门包」清单（只有元数据规则用），除非缓存还没过期。放几份刚生成的清单，
  它就不会尝试联网；里面放一个占位的名字，Go 的那份是空的它会报错退出。
- 有没有命中退出码都是 0，出错是 1；规则自己出错写在 errors 里，也算没查完。
- threat-* 是可疑的行为，给警告；capability-* 只说明代码有某种能力，比如读文件，正常的包也会命中，
  记成 info 给审核员参考。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from pydantic import BaseModel, TypeAdapter

from app.checker.base import CheckContext, Checker
from app.checker.contracts import Finding
from app.checker.findings import CheckerError, make_finding
from app.checker.tools import Tool, location, parse_output, run_tool
from app.enums import FindingLevel

TOOL = Tool("guarddog", "3.2.0")
_CAPABILITY = "capability-"
_TOP_PACKAGES = tuple(f"top_{name}_packages.json" for name in ("pypi", "npm", "rubygems", "go"))


class _Hit(BaseModel):
    location: str
    message: str


class _Report(BaseModel):
    """results：规则名 → 命中的位置，没命中时是空对象。"""

    results: dict[str, list[_Hit] | dict[str, object]]
    errors: dict[str, str]


_ADAPTER = TypeAdapter(_Report)


def _write_stub_lists(directory: Path) -> None:
    directory.mkdir()
    content = json.dumps({"downloaded_timestamp": int(time.time()), "packages": ["placeholder"]})
    for name in _TOP_PACKAGES:
        (directory / name).write_text(content, encoding="utf-8")


def _finding(rule: str, hit: _Hit) -> Finding:
    level = FindingLevel.INFO if rule.startswith(_CAPABILITY) else FindingLevel.WARNING
    file, line = location(hit.location)
    return make_finding(rule, level, hit.message, file=file, line=line)


async def check(ctx: CheckContext) -> list[Finding]:
    lists = ctx.scratch / "guarddog-lists"
    _write_stub_lists(lists)
    done = await run_tool(
        TOOL,
        ("pypi", "scan", str(ctx.root), "--output-format", "json"),
        scratch=ctx.scratch,
        env={"GUARDDOG_TOP_PACKAGES_CACHE_LOCATION": str(lists)},
    )
    report = parse_output(TOOL, _ADAPTER, done.stdout)
    if report.errors:
        raise CheckerError(f"GuardDog 有 {len(report.errors)} 条规则没跑成")
    return [
        _finding(rule, hit)
        for rule, hits in report.results.items()
        if isinstance(hits, list)
        for hit in hits
    ]


CHECKER = Checker(name="guarddog", version=TOOL.version, check=check, tool=TOOL.name)
