"""自动检查的输入和报告（docs/design/store-v1.md 4.6）。

store-worker 把制品发给 store-checker，拿回 CheckReport。检查器解析的是不受信的内容，只在
store-checker 的进程里跑；store-api、store-worker 不直接跑检查器。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, Field

from app.enums import CheckResult, FindingLevel

FINDINGS_MAX = 200
PACKAGE_MAX_BYTES = 8 * 1024 * 1024  # 制品的上限（3.5），store-checker 的请求体也按它限
# 八项检查的名字，报告里就按这个顺序
CHECKERS = (
    "structure",
    "runtime",
    "code",
    "guarddog",
    "secrets",
    "text",
    "skill_scan",
    "license",
)


class Finding(BaseModel):
    rule: str = Field(max_length=100, description="规则名，或 rules/ 的错误码")
    level: FindingLevel
    file: str | None = Field(default=None, description="包内路径；整个包的问题为空")
    line: int | None = None
    message: str = Field(max_length=1000)


class CheckerResult(BaseModel):
    """一个检查器的结论。result 是 error 时 findings 里有一条说明，不带内部细节。"""

    checker: str = Field(max_length=32)
    checker_version: str = Field(max_length=64)
    result: CheckResult
    findings: list[Finding] = Field(default_factory=list, max_length=FINDINGS_MAX)
    started_at: datetime
    finished_at: datetime


class InspectedOut(BaseModel):
    """结构检查通过后读出来的内容，写进 package_version。"""

    manifest: dict[str, Any]
    risk: str
    permissions: dict[str, Any]
    permissions_sha256: str


class CheckReport(BaseModel):
    """inspected 为空：结构这一项没通过，后面的检查器没有跑。"""

    results: list[CheckerResult]
    inspected: InspectedOut | None

    def passed(self) -> bool:
        """每一项都是 passed 或 warning，而且结构通过了，才算通过；error 不算。"""
        good = {CheckResult.PASSED, CheckResult.WARNING}
        ok = bool(self.results) and all(item.result in good for item in self.results)
        return ok and self.inspected is not None

    def is_complete(self) -> bool:
        """该跑的都有结论：结构没通过时只有这一项，通过了就八项齐全。少一项不能当作通过。"""
        expected = CHECKERS if self.inspected is not None else CHECKERS[:1]
        return tuple(item.checker for item in self.results) == expected


class CheckRunner(Protocol):
    async def run(self, package: bytes) -> CheckReport:
        """跑一次全部检查。连不上、超时、响应不合约定时抛异常，由任务重试。"""
        ...
