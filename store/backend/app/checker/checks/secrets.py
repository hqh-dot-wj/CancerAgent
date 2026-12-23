"""第五项，密钥（docs/design/store-v1.md 4.6）：gitleaks 扫全部文本文件，发现就不通过。

gitleaks 8.30.1，MIT，https://github.com/gitleaks/gitleaks/tree/v8.30.1
命令：gitleaks dir <目录> --report-format json --report-path - …

- 文件换成 0001.py 这样的中性名字，平铺在一个目录里，查到以后再对回来：
  - 它的默认规则按路径放行一批文件（node_modules/、uv.lock 这类），换了名字就都会扫；
  - 包里也没法放 .gitleaks.toml、.gitleaksignore 改它的规则。
- 每个文件前面垫一个空行，行号再减回来：它按开头几个字节认文件类型，正文以 MZ、%! 开头的文本会被
  当成二进制跳过，而且不报错。
- --ignore-gitleaks-allow：不认代码里的 gitleaks:allow 注释。
- 退出码：没发现是 0；发现了默认是 1，和出错一样，所以改成 10。
- 说明里只写规则、文件和行号。--redact 让它的输出里也没有密钥原文。
"""

from __future__ import annotations

import asyncio
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, Field, TypeAdapter

from app.checker.base import CheckContext, Checker
from app.checker.contracts import Finding
from app.checker.findings import CheckerError, make_finding
from app.checker.tools import Tool, parse_output, run_tool
from app.enums import FindingLevel

LEAKS_EXIT_CODE = 10
TOOL = Tool("gitleaks", "8.30.1", exit_codes=frozenset({0, LEAKS_EXIT_CODE}))
_FLAGS = (
    "--report-format=json",
    "--report-path=-",
    f"--exit-code={LEAKS_EXIT_CODE}",
    "--ignore-gitleaks-allow",
    "--redact",
    "--no-banner",
    "--no-color",
    "--log-level=error",
)
_PADDING = b"\n"


class _Leak(BaseModel):
    """只取这三项，别的字段（Match、Secret 等）不读。"""

    rule: str = Field(alias="RuleID")
    file: str = Field(alias="File")
    line: int = Field(alias="StartLine")


# 没有发现时，有的版本输出 null，有的输出 []
_ADAPTER = TypeAdapter(list[_Leak] | None)


def _lay_out(ctx: CheckContext, directory: Path) -> dict[str, str]:
    """把文本文件平铺到 directory，返回新名字 → 包内路径。"""
    directory.mkdir()
    names: dict[str, str] = {}
    for file in ctx.package.files:
        if file.is_text:
            name = f"{len(names):04d}{PurePosixPath(file.path).suffix}"
            names[name] = file.path
            (directory / name).write_bytes(_PADDING + ctx.files[file.path])
    return names


def _finding(leak: _Leak, names: dict[str, str]) -> Finding:
    name = leak.file.replace("\\", "/").rpartition("/")[2]
    if name not in names:
        raise CheckerError("gitleaks 报了不认识的文件")
    message = f"疑似写死的密钥（规则 {leak.rule}），改成清单里 x-secret 的配置项"
    line = max(leak.line - 1, 1)
    return make_finding(leak.rule, FindingLevel.ERROR, message, file=names[name], line=line)


async def check(ctx: CheckContext) -> list[Finding]:
    directory = ctx.scratch / "texts"
    names = await asyncio.to_thread(_lay_out, ctx, directory)
    done = await run_tool(TOOL, ("dir", *_FLAGS, str(directory)), scratch=ctx.scratch)
    leaks = parse_output(TOOL, _ADAPTER, done.stdout) or []
    if bool(leaks) != (done.exit_code == LEAKS_EXIT_CODE):
        raise CheckerError("gitleaks 的退出码和报告对不上")
    return [_finding(leak, names) for leak in leaks]


CHECKER = Checker(name="secrets", version=TOOL.version, check=check, tool=TOOL.name)
