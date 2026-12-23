"""第七项，技能的静态分析（docs/design/store-v1.md 4.6）：Cisco skill-scanner。

cisco-ai-skill-scanner 2.3.4，Apache-2.0，https://github.com/cisco-ai-defense/skill-scanner/tree/2.3.4
命令：skill-scanner scan <技能目录> --format json --compact --cel-mode off

- 默认只跑离线的分析器（静态规则、字节码、管道、关联）。LLM 评审、VirusTotal、AI Defense、OSV 都要加
  参数才开，这里一个也不加；镜像里也没装 LLM 和服务端用到的库。
- --cel-mode off：默认的 shadow 模式只拿 CEL 规则做对比，不改结果，却会另起一个常驻进程。
- 有没有命中退出码都是 0，扫描出错是 1，参数不对是 2；有分析器没跑成时写在 analyzers_failed 里。
- INFO 级的是建议，如「没写 license」，记成 info；LOW 以上给警告。
"""

from __future__ import annotations

from pydantic import BaseModel, TypeAdapter

from app.checker.base import CheckContext, Checker
from app.checker.contracts import Finding
from app.checker.findings import CheckerError, make_finding
from app.checker.tools import Tool, parse_output, run_tool
from app.enums import FindingLevel

TOOL = Tool("skill-scanner", "2.3.4")
_INFO = "INFO"
# 它用到的数值库默认按核数开线程，每个线程都要预留内存
_SINGLE_THREAD = {"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}


class _Hit(BaseModel):
    rule_id: str
    severity: str
    title: str
    file_path: str | None
    line_number: int | None


class _Report(BaseModel):
    findings: list[_Hit]
    analyzers_failed: list[dict[str, object]] | None = None


_ADAPTER = TypeAdapter(_Report)


def _finding(hit: _Hit, directory: str) -> Finding:
    level = FindingLevel.INFO if hit.severity == _INFO else FindingLevel.WARNING
    file = f"{directory}/{hit.file_path}" if hit.file_path else None
    message = f"{hit.title}（{hit.severity}）"
    return make_finding(hit.rule_id, level, message, file=file, line=hit.line_number)


async def check(ctx: CheckContext) -> list[Finding]:
    directory = ctx.skill_directory
    if directory is None:
        return []
    target = str(ctx.root / directory)
    arguments = ("scan", target, "--format", "json", "--compact", "--cel-mode", "off")
    done = await run_tool(TOOL, arguments, scratch=ctx.scratch, env=_SINGLE_THREAD)
    report = parse_output(TOOL, _ADAPTER, done.stdout)
    if report.analyzers_failed:
        raise CheckerError(f"skill-scanner 有 {len(report.analyzers_failed)} 个分析器没跑成")
    return [_finding(hit, directory) for hit in report.findings]


CHECKER = Checker(name="skill_scan", version=TOOL.version, check=check, tool=TOOL.name)
