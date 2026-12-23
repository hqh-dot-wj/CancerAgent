"""许可证（docs/design/store-v1.md 4.6 第 8 项）：不合法的不通过，不在名单里的给警告。"""

from __future__ import annotations

import pytest

from app.checker.checks import license
from app.checker.settings import DEFAULT_LICENSE_ALLOWLIST
from app.enums import CheckResult
from tests.support.checks import checker_settings, rules_of, run_one
from tests.support.packages import function_manifest, function_package

pytestmark = pytest.mark.unit
ALLOWLIST = checker_settings().license_allow_set()


@pytest.mark.parametrize(
    "expression",
    [
        "MIT",
        "Apache-2.0 AND MIT",
        # 任选其一，有一个在名单里就行
        "GPL-3.0-only OR MIT",
        "(MIT OR GPL-2.0-only) AND BSD-3-Clause",
        # 例外只会放宽条件
        "Apache-2.0 WITH LLVM-exception",
    ],
)
def test_listed_licenses_pass(expression: str) -> None:
    assert license.inspect(expression, ALLOWLIST) == []


@pytest.mark.parametrize(
    "expression",
    [
        "GPL-3.0-only",
        "MIT AND GPL-3.0-only",
        "GPL-2.0-only WITH Classpath-exception-2.0",
        "LicenseRef-Example-Internal",
        "MIT AND LicenseRef-Example-Internal",
    ],
)
def test_other_licenses_are_a_warning(expression: str) -> None:
    [finding] = license.inspect(expression, ALLOWLIST)
    assert (finding.rule, finding.level.value) == ("license-not-listed", "warning")
    assert finding.message == f"许可证 {expression} 不在许可名单里"


@pytest.mark.parametrize("expression", ["", "MIT AND", "NoSuchLicense-1.0", "MIT OR (", "MIT MIT"])
def test_invalid_expressions_fail(expression: str) -> None:
    [finding] = license.inspect(expression, ALLOWLIST)
    assert (finding.rule, finding.level.value) == ("license-invalid", "error")


def test_allowlist_comes_from_the_settings() -> None:
    package = function_package(function_manifest(license="Apache-2.0"))
    assert "Apache-2.0" in DEFAULT_LICENSE_ALLOWLIST
    assert run_one(license.CHECKER, package).result is CheckResult.PASSED
    result = run_one(license.CHECKER, package, license_allowlist="MIT, ISC")
    assert result.result is CheckResult.WARNING
    assert rules_of(result) == {"license-not-listed"}
