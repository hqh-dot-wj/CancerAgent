"""运行环境的检查（docs/design/store-v1.md 4.6 第 2 项、8.3）：声明的依赖都要在运行环境里。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.checker.checks import runtime
from app.checker.contracts import CheckerResult
from app.checker.script_metadata import ScriptMetadataError, read_script_metadata
from app.enums import CheckResult
from tests.support.checks import rules_of, run_one
from tests.support.packages import function_manifest, function_package, skill_package

pytestmark = pytest.mark.unit

SCRIPT = "skills/weekly-report/scripts/render.py"
RUNTIME = {
    "name": "python-3.13",
    "python_version": "3.13.14",
    "distributions": [
        {"name": "httpx", "version": "0.28.1"},
        {"name": "python-docx", "version": "1.2.0"},
        {"name": "uvloop", "version": "0.22.1"},
    ],
}


@pytest.fixture
def runtimes_file(tmp_path: Path) -> str:
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(RUNTIME), encoding="utf-8")
    return str(path)


def check_requires(requires: list[str], runtimes_file: str | None) -> CheckerResult:
    manifest = function_manifest(runtime={"base": "python-3.13", "requires": requires})
    return run_one(runtime.CHECKER, function_package(manifest), runtimes_file=runtimes_file)


def script(*metadata: str) -> str:
    """带内联元数据的脚本，metadata 是 TOML 的各行。"""
    lines = ["#!/usr/bin/env python3", "# /// script", *(f"# {line}" for line in metadata), "# ///"]
    return "\n".join([*lines, "", "print(1)", ""])


def check_script(source: str, runtimes_file: str | None) -> CheckerResult:
    return run_one(
        runtime.CHECKER, skill_package(extra={SCRIPT: source}), runtimes_file=runtimes_file
    )


def test_installed_dependencies_pass(runtimes_file: str) -> None:
    """名字按 PEP 503 规范化以后再比。"""
    result = check_requires(["httpx>=0.27,<1", "Python_Docx==1.2.0"], runtimes_file)
    assert (result.result, result.findings) == (CheckResult.PASSED, [])


@pytest.mark.parametrize(
    ("requirement", "rule", "message"),
    [
        ("pandas", "dependency-missing", "运行环境 python-3.13 里没有 pandas"),
        (
            "httpx>=0.29",
            "dependency-version",
            "运行环境 python-3.13 里的 httpx 是 0.28.1，不满足「httpx>=0.29」",
        ),
    ],
)
def test_unmet_dependencies_fail(
    requirement: str, rule: str, message: str, runtimes_file: str
) -> None:
    result = check_requires([requirement], runtimes_file)
    assert result.result is CheckResult.FAILED
    [finding] = result.findings
    assert (finding.rule, finding.file, finding.message) == (rule, "manifest.json", message)


def test_extras_need_a_look(runtimes_file: str) -> None:
    """清单只列装了哪些库，看不出附加依赖装没装齐。"""
    result = check_requires(["httpx[http2]"], runtimes_file)
    assert result.result is CheckResult.WARNING
    [finding] = result.findings
    assert finding.rule == "dependency-extra"
    assert finding.message == "httpx 的附加依赖 http2 装没装齐，要人工核对"


@pytest.mark.parametrize("package", [function_package(), skill_package()])
def test_file_is_not_needed_without_dependencies(package: bytes) -> None:
    result = run_one(runtime.CHECKER, package)
    assert (result.result, result.findings) == (CheckResult.PASSED, [])


def test_missing_file_is_an_error_not_a_pass() -> None:
    result = check_requires(["httpx"], None)
    assert result.result is CheckResult.ERROR
    assert "STORE_RUNTIMES_FILE" in result.findings[0].message


@pytest.mark.parametrize("content", ["", "[]", '{"name": "python-3.13"}'])
def test_broken_file_is_an_error_without_its_path(content: str, tmp_path: Path) -> None:
    path = tmp_path / "runtime.json"
    path.write_text(content, encoding="utf-8")
    result = check_requires(["httpx"], str(path))
    assert result.result is CheckResult.ERROR
    assert str(tmp_path) not in result.findings[0].message


def test_file_of_another_runtime_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(RUNTIME | {"name": "python-3.12"}), encoding="utf-8")
    result = check_requires(["httpx"], str(path))
    assert result.result is CheckResult.ERROR


def test_script_dependencies_are_checked(runtimes_file: str) -> None:
    source = script('requires-python = ">=3.12"', 'dependencies = ["httpx", "pandas>=2"]')
    result = check_script(source, runtimes_file)
    assert result.result is CheckResult.FAILED
    [finding] = result.findings
    assert (finding.rule, finding.file, finding.line) == ("dependency-missing", SCRIPT, 2)


@pytest.mark.security
@pytest.mark.parametrize(
    ("dependency", "rule", "message"),
    [
        ("not a demo-value", "dependency-invalid", "第 2 项依赖不是 PEP 508 的写法"),
        (
            "httpx @ https://user:demo-value@files.example.test/httpx.whl",
            "dependency-url",
            "httpx 不能从地址安装，只能用运行环境里预装的库",
        ),
        (
            "HTTPX >= 0.29 ; python_version != 'demo-value'",
            "dependency-version",
            "运行环境 python-3.13 里的 httpx 是 0.28.1，不满足「httpx>=0.29」",
        ),
    ],
)
def test_script_dependencies_must_come_from_the_runtime(
    dependency: str, rule: str, message: str, runtimes_file: str
) -> None:
    """清单里的写法结构检查时就查过，脚本里的在这里才查。

    地址里可能有口令，写错的依赖里什么都可能有：说明里只写第几项，或者解析出来的名字和版本范围。
    """
    listed = json.dumps(["httpx", dependency])
    result = check_script(script(f"dependencies = {listed}"), runtimes_file)
    assert result.result is CheckResult.FAILED
    assert [(item.rule, item.message) for item in result.findings] == [(rule, message)]


def test_markers_are_evaluated_for_the_sandbox(runtimes_file: str) -> None:
    """不管在哪里跑检查，都按 Linux 上的 CPython 3.13 算。"""
    needed = "uvloop; sys_platform != 'win32' and python_version >= '3.13'"
    skipped = "pywin32; sys_platform == 'win32'"
    result = check_script(script(f'dependencies = ["{needed}", "{skipped}"]'), runtimes_file)
    assert result.result is CheckResult.PASSED


@pytest.mark.parametrize("with_file", [True, False])
@pytest.mark.parametrize(
    ("requires_python", "result"),
    [
        (">=3.12", CheckResult.PASSED),
        (">=3.13.2,<3.14", CheckResult.PASSED),
        (">=3.14", CheckResult.FAILED),
        ("<3.13", CheckResult.FAILED),
        ("three", CheckResult.FAILED),
    ],
)
def test_requires_python_must_include_the_runtime(
    requires_python: str, result: CheckResult, with_file: bool, runtimes_file: str
) -> None:
    source = script(f'requires-python = "{requires_python}"')
    checked = check_script(source, runtimes_file if with_file else None)
    assert checked.result is result
    assert rules_of(checked) <= {"requires-python"}


@pytest.mark.parametrize(
    ("requires_python", "message"),
    [
        ("demo-value", "requires-python 不是 PEP 440 的写法"),
        (" >= 3.14 ", "requires-python「>=3.14」不包含 python-3.13"),
    ],
)
def test_requires_python_is_not_quoted_as_written(
    requires_python: str, message: str, runtimes_file: str
) -> None:
    result = check_script(script(f'requires-python = "{requires_python}"'), runtimes_file)
    assert [item.message for item in result.findings] == [message]


def test_exact_patch_version_comes_from_the_file(runtimes_file: str) -> None:
    result = check_script(script('requires-python = "==3.13.1"'), runtimes_file)
    assert result.result is CheckResult.FAILED


@pytest.mark.parametrize(
    "source",
    [
        script("dependencies = ["),
        script('dependencies = "httpx"'),
        script("dependencies = [1]"),
        script() + script(),
    ],
)
def test_malformed_metadata_fails(source: str, runtimes_file: str) -> None:
    result = check_script(source, runtimes_file)
    assert result.result is CheckResult.FAILED
    assert rules_of(result) == {"script-metadata"}


def test_metadata_reader_follows_pep_723() -> None:
    """文档里的例子：注释里夹着空的 # 行，块在文件中间也认，别的类型的块不管。"""
    source = """import sys

# /// script
# requires-python = ">=3.11"
#
# dependencies = [
#   "httpx<1",
#   "rich",
# ]
# ///

print(sys.argv)
"""
    found = read_script_metadata(source)
    assert found is not None
    assert (found.line, found.requires_python) == (3, ">=3.11")
    assert found.dependencies == ["httpx<1", "rich"]
    assert read_script_metadata(source.replace("/// script", "/// other")) is None
    assert read_script_metadata(source.replace("# ///\n", "")) is None
    assert read_script_metadata("print(1)\n") is None


def test_metadata_reader_takes_the_last_end_of_a_comment_run() -> None:
    """和 PEP 的参考正则一样，内容取到连续注释里最后一个结尾。"""
    source = "# /// script\n# dependencies = []\n# ///\n# 说明\n# ///\n"
    with pytest.raises(ScriptMetadataError):
        read_script_metadata(source)
