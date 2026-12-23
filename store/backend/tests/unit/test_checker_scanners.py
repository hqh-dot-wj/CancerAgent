"""外部扫描器（docs/design/store-v1.md 4.6 第 4、5、7 项）。

用测试里写的小脚本代替，输出的格式和真的一样；真的在检查器镜像里跑。密钥都是明显的假值。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.checker.base import Checker
from app.checker.checks import guarddog, secrets, skill_scan
from app.checker.contracts import CheckerResult
from app.enums import CheckResult, FindingLevel
from tests.support.checks import install_tool, rules_of, run_one
from tests.support.packages import function_package, skill_package

pytestmark = [pytest.mark.unit, pytest.mark.security]

FAKE_SECRET = "test-secret-value-01"
MAIN = "src/echo_tool/main.py"

# 和 gitleaks 8.30.1 的 dir --report-format json 同格式：逐个文件找 FAKE_SECRET，找到时退出码是 10。
# 故意不管 --redact，把原文也放进输出，看报告里会不会带出来
GITLEAKS = f"""
import json, pathlib, sys

leaks = []
for path in sorted(pathlib.Path(sys.argv[-1]).iterdir()):
    for number, line in enumerate(path.read_text("utf-8").split("\\n"), start=1):
        if "{FAKE_SECRET}" in line:
            leak = {{"RuleID": "generic-api-key", "Description": "Detected a Generic API Key"}}
            leak |= {{"StartLine": number, "EndLine": number, "File": str(path)}}
            leaks.append(leak | {{"Match": line, "Secret": "{FAKE_SECRET}", "Commit": ""}})
print(json.dumps(leaks))
sys.exit(10 if leaks else 0)
"""


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """放假扫描器的目录，PATH 上只有它：本机真装了的也不会用到。"""
    directory = tmp_path / "bin"
    directory.mkdir()
    monkeypatch.setenv("PATH", str(directory))
    return directory


def printing(output: Any, exit_code: int = 0) -> str:
    """原样输出一段 JSON 就退出的脚本。"""
    text = output if isinstance(output, str) else json.dumps(output)
    return f"import sys\nprint({text!r})\nsys.exit({exit_code})\n"


def levels(result: CheckerResult) -> dict[str, FindingLevel]:
    return {finding.rule: finding.level for finding in result.findings}


# ---- gitleaks


def test_package_with_a_secret_fails_without_leaking_it(tools: Path) -> None:
    install_tool(tools, "gitleaks", GITLEAKS)
    source = f'import os\n\nAPI_KEY = "{FAKE_SECRET}"\n'
    result = run_one(secrets.CHECKER, function_package(extra={MAIN: source}))
    assert result.result is CheckResult.FAILED
    [finding] = result.findings
    assert (finding.rule, finding.file, finding.line) == ("generic-api-key", MAIN, 3)
    assert FAKE_SECRET not in result.model_dump_json()


def test_every_text_file_is_scanned_under_a_neutral_name(tools: Path) -> None:
    """gitleaks 默认按路径放行一批文件，还会读包里的配置；换了名字、平铺以后都不起作用。"""
    install_tool(tools, "gitleaks", GITLEAKS)
    root = "skills/weekly-report"
    extra = {
        f"{root}/scripts/node_modules/tool.py": f'KEY = "{FAKE_SECRET}"\n',
        f"{root}/assets/package-lock.json": f'{{"key": "{FAKE_SECRET}"}}\n',
        f"{root}/references/config.toml": f"key = '{FAKE_SECRET}'\n",
        "README.md": f"# 写周报\n\n{FAKE_SECRET}\n",
    }
    result = run_one(secrets.CHECKER, skill_package(extra=extra))
    assert {finding.file for finding in result.findings} == set(extra)


def test_no_secret_passes(tools: Path) -> None:
    install_tool(tools, "gitleaks", GITLEAKS)
    for package in (function_package(), skill_package()):
        result = run_one(secrets.CHECKER, package)
        assert (result.result, result.findings) == (CheckResult.PASSED, [])


@pytest.mark.parametrize(
    ("output", "exit_code"),
    [([], 10), ([{"RuleID": "x", "File": "0000.py", "StartLine": 1}], 0)],
)
def test_exit_code_and_report_must_agree(tools: Path, output: Any, exit_code: int) -> None:
    """说有发现却没列出来，或者反过来，都是没查清楚。"""
    install_tool(tools, "gitleaks", printing(output, exit_code))
    assert run_one(secrets.CHECKER, function_package()).result is CheckResult.ERROR


# ---- GuardDog


def guarddog_report(**rules: Any) -> dict[str, Any]:
    """3.2.0 的 pypi scan --output-format json。没命中的规则是空对象。"""
    results = {"threat-runtime-obfuscation": {}, "capability-filesystem-read": {}} | rules
    return {"issues": 1, "errors": {}, "results": results, "path": "/scan", "risks": []}


def test_guarddog_threats_warn_and_capabilities_inform(tools: Path) -> None:
    hit = {"location": f"{MAIN}:2", "code": "x", "message": "示例"}
    rules = {"threat-process-hooks": [hit], "capability-network-outbound": [hit]}
    install_tool(tools, "guarddog", printing(guarddog_report(**rules)))
    result = run_one(guarddog.CHECKER, function_package())
    assert result.result is CheckResult.WARNING
    assert levels(result) == {
        "threat-process-hooks": FindingLevel.WARNING,
        "capability-network-outbound": FindingLevel.INFO,
    }
    assert {(finding.file, finding.line) for finding in result.findings} == {(MAIN, 2)}


def test_guarddog_capabilities_alone_pass(tools: Path) -> None:
    hit = {"location": f"{MAIN}:2", "code": "x", "message": "示例"}
    report = guarddog_report(**{"capability-network-outbound": [hit]})
    install_tool(tools, "guarddog", printing(report))
    assert run_one(guarddog.CHECKER, function_package()).result is CheckResult.PASSED


def test_guarddog_rule_errors_are_not_a_pass(tools: Path) -> None:
    report = guarddog_report() | {"errors": {"threat-process-hooks": "没跑成"}}
    install_tool(tools, "guarddog", printing(report))
    assert run_one(guarddog.CHECKER, function_package()).result is CheckResult.ERROR


def test_guarddog_gets_fresh_lists_so_it_does_not_go_online(tools: Path) -> None:
    """它启动时会更新热门包清单，缓存没过期才不去；空的又会报错。看到四份刚生成的清单才算过。"""
    source = f"""
import json, os, pathlib, sys, time

lists = [json.loads(path.read_text("utf-8"))
         for path in pathlib.Path(os.environ["GUARDDOG_TOP_PACKAGES_CACHE_LOCATION"]).iterdir()]
fresh = [item for item in lists
         if item["packages"] and time.time() - item["downloaded_timestamp"] < 600]
print({json.dumps(guarddog_report())!r})
sys.exit(0 if len(fresh) == 4 else 1)
"""
    install_tool(tools, "guarddog", source)
    assert run_one(guarddog.CHECKER, function_package()).result is CheckResult.PASSED


# ---- skill-scanner


def scanner_report(*findings: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """2.3.4 的 scan --format json --compact。"""
    return {"skill_name": "weekly-report", "is_safe": True, "findings": list(findings)} | extra


def scanner_hit(severity: str, file_path: str | None = "scripts/render.py") -> dict[str, Any]:
    return {
        "rule_id": f"RULE_{severity}",
        "severity": severity,
        "title": "示例",
        "file_path": file_path,
        "line_number": 3 if file_path else None,
        "snippet": "x",
    }


def test_skill_scanner_findings_are_warnings_at_most(tools: Path) -> None:
    report = scanner_report(scanner_hit("CRITICAL"), scanner_hit("LOW"), scanner_hit("INFO", None))
    install_tool(tools, "skill-scanner", printing(report))
    result = run_one(skill_scan.CHECKER, skill_package())
    assert result.result is CheckResult.WARNING
    assert levels(result) == {
        "RULE_CRITICAL": FindingLevel.WARNING,
        "RULE_LOW": FindingLevel.WARNING,
        "RULE_INFO": FindingLevel.INFO,
    }
    first = result.findings[0]
    assert (first.file, first.line) == ("skills/weekly-report/scripts/render.py", 3)


def test_skill_scanner_failed_analyzers_are_not_a_pass(tools: Path) -> None:
    report = scanner_report(analyzers_failed=[{"analyzer": "static", "error": "没跑成"}])
    install_tool(tools, "skill-scanner", printing(report))
    assert run_one(skill_scan.CHECKER, skill_package()).result is CheckResult.ERROR


def test_function_package_does_not_need_the_skill_scanner(tools: Path) -> None:
    result = run_one(skill_scan.CHECKER, function_package())
    assert (result.result, result.findings) == (CheckResult.PASSED, [])


# ---- 三个共同的

SCANNERS = [
    pytest.param(guarddog.CHECKER, id="guarddog"),
    pytest.param(secrets.CHECKER, id="gitleaks"),
    pytest.param(skill_scan.CHECKER, id="skill-scanner"),
]


@pytest.mark.parametrize("checker", SCANNERS)
def test_missing_scanner_is_an_error(checker: Checker, tools: Path) -> None:
    result = run_one(checker, skill_package())
    assert result.result is CheckResult.ERROR
    assert result.findings[0].message == f"没有找到 {checker.tool}"


@pytest.mark.parametrize("checker", SCANNERS)
def test_skipped_scanner_is_a_warning_so_a_person_reviews_it(checker: Checker, tools: Path) -> None:
    result = run_one(checker, skill_package(), checker_skip=str(checker.tool))
    assert result.result is CheckResult.WARNING
    assert result.findings[0].message.startswith("开发环境跳过")


@pytest.mark.parametrize("checker", SCANNERS)
@pytest.mark.parametrize(
    "source",
    [
        pytest.param("import sys\nprint('[]')\nsys.exit(1)\n", id="exit-code"),
        pytest.param("print('Traceback')\n", id="not-json"),
        pytest.param("print('{\"other\": 1}')\n", id="unknown-format"),
        pytest.param("", id="no-output"),
        pytest.param("import time\ntime.sleep(30)\n", id="timeout"),
        pytest.param("while True:\n    print('x' * 65536)\n", id="endless-output"),
    ],
)
def test_scanner_that_goes_wrong_is_never_a_pass(
    checker: Checker, source: str, tools: Path
) -> None:
    """出错退出、输出读不懂、不结束、输出没完没了，都记成 error，说明里没有路径和堆栈。"""
    install_tool(tools, str(checker.tool), source)
    result = run_one(checker, skill_package(), checker_tool_timeout_seconds=2)
    assert result.result is CheckResult.ERROR
    [finding] = result.findings
    assert finding.rule in {"check-error", "check-timeout"}
    assert str(tools) not in finding.message
    assert "Traceback" not in finding.message


@pytest.mark.parametrize("checker", SCANNERS)
def test_scanner_environment_has_no_proxy_or_credentials(
    checker: Checker, tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """代理、令牌、仓库自己的设置都不传；工作目录、家目录是空的临时目录，不在包里。"""
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:3128")
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_SECRET)
    monkeypatch.setenv("STORE_DATABASE_URL", FAKE_SECRET)
    seen = tmp_path / "seen.json"
    source = f"""
import json, os, pathlib

seen = {{"env": dict(os.environ), "cwd": os.getcwd(), "files": os.listdir()}}
pathlib.Path({str(seen)!r}).write_text(json.dumps(seen), "utf-8")
"""
    install_tool(tools, str(checker.tool), source)
    run_one(checker, skill_package())
    found = json.loads(seen.read_text("utf-8"))
    names = {name.upper() for name in found["env"]}
    assert not names & {"HTTPS_PROXY", "GITHUB_TOKEN", "STORE_DATABASE_URL"}
    assert FAKE_SECRET not in json.dumps(found["env"])
    assert Path(found["env"]["HOME"]).name == Path(found["cwd"]).name == f"{checker.tool}-home"
    assert found["files"] == []


def test_rules_of_a_broken_scanner_are_ours(tools: Path) -> None:
    install_tool(tools, "gitleaks", printing([], 1))
    assert rules_of(run_one(secrets.CHECKER, function_package())) == {"check-error"}
