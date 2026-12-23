"""用 Bandit 扫包里的 Python 文件（docs/design/store-v1.md 4.6 第 3 项），只取中、高级别的结果。

Bandit 只解析语法树，不导入也不执行。版本由 uv.lock 的 checker 依赖组固定。
不认 # nosec 注释：那是发布者自己写的，不能用来关掉检查。
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from importlib.metadata import version

from bandit.core.config import BanditConfig
from bandit.core.constants import LOW, MEDIUM
from bandit.core.manager import BanditManager

BANDIT_VERSION = version("bandit")
_DYNAMIC_CODE = "dynamic-code"
_PROCESS = "undeclared-subprocess"
# 自己的规则已经报过的，同一个文件里就不再列 Bandit 的：B102 是 exec，B307 是 eval，其余是起子进程
COVERED_BY: Mapping[str, str] = {
    "B102": _DYNAMIC_CODE,
    "B307": _DYNAMIC_CODE,
    "B602": _PROCESS,
    "B604": _PROCESS,
    "B605": _PROCESS,
    "B609": _PROCESS,
}
# 中、高级别的说明里，只有 B103（改文件权限）会带上代码里的字符串，去掉这一段
_QUOTED_ARGUMENT = re.compile(r" on file \(.*\)", re.DOTALL)


@dataclass(frozen=True, slots=True)
class BanditIssue:
    file: str
    line: int
    test_id: str
    text: str


@dataclass(frozen=True, slots=True)
class BanditReport:
    """skipped 是没扫到的文件：语法不对、Bandit 自己出错，或者被它的默认规则排除了。"""

    issues: list[BanditIssue]
    skipped: frozenset[str]


def scan(files: Mapping[str, str]) -> BanditReport:
    """files 是磁盘上的路径 → 包内路径。"""
    manager = BanditManager(BanditConfig(), "file", quiet=True, ignore_nosec=True)
    manager.discover_files(list(files))
    manager.run_tests()
    found = manager.get_issue_list(sev_level=MEDIUM, conf_level=LOW)
    issues = [
        BanditIssue(
            files[item.fname], item.lineno, item.test_id, _QUOTED_ARGUMENT.sub("", str(item.text))
        )
        for item in found
    ]
    failed = {name for name, _ in manager.skipped}
    missed = failed | (files.keys() - set(manager.files_list))
    return BanditReport(issues, frozenset(files[name] for name in missed))


def without_covered(
    issues: Collection[BanditIssue], reported: Collection[tuple[str, str]]
) -> Iterator[BanditIssue]:
    """reported 是自己的规则报过的 (包内路径, 规则)。"""
    for issue in issues:
        if (issue.file, COVERED_BY.get(issue.test_id)) not in reported:
            yield issue
