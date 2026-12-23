"""能不能安装、升级的检查和版本号比较（docs/design/store-v1.md 7.2 第 2 步、3.2）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import Settings
from app.toolhub.admin.package_checks import Candidate, block_reasons, platform_mismatch
from app.toolhub.enums import InstallBlock
from app.toolhub.packages.versions import is_newer, is_prerelease, newest_first
from app.toolhub.store_tables import StorePackageVersionTable

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


def _candidate(**overrides: object) -> Candidate:
    values: dict[str, object] = {
        "package_id": "com.example/weekly-report",
        "version": "1.2.0",
        "status": "published",
        "risk": "L1",
        "platform": ">=1.0,<2",
        "published_at": NOW - timedelta(hours=2),
    }
    row = StorePackageVersionTable(**(values | overrides))
    return Candidate(
        version=row,
        publisher="example",
        index_expires_at=NOW + timedelta(days=1),
        installed_version=None,
    )


def _codes(candidate: Candidate, settings: Settings) -> list[InstallBlock]:
    return [item.code for item in block_reasons(candidate, settings, NOW)]


def test_installable_version_has_no_reasons(test_settings: Settings) -> None:
    assert _codes(_candidate(), test_settings) == []


@pytest.mark.parametrize("expires_at", [None, NOW, NOW - timedelta(seconds=1)])
def test_stale_index(test_settings: Settings, expires_at: datetime | None) -> None:
    candidate = replace(_candidate(), index_expires_at=expires_at)
    assert _codes(candidate, test_settings) == [InstallBlock.STORE_INDEX_STALE]


def test_withdrawn_or_unknown_publisher(test_settings: Settings) -> None:
    blocked = [InstallBlock.PACKAGE_NOT_INSTALLABLE]
    assert _codes(_candidate(status="withdrawn"), test_settings) == blocked
    assert _codes(replace(_candidate(), publisher=None), test_settings) == blocked


def test_publisher_allow_list(test_settings: Settings) -> None:
    allowed = test_settings.model_copy(
        update={"toolhub_store_allowed_publishers": "other, example"}
    )
    denied = test_settings.model_copy(update={"toolhub_store_allowed_publishers": "other"})
    assert _codes(_candidate(), allowed) == []
    assert _codes(_candidate(), denied) == [InstallBlock.PACKAGE_NOT_INSTALLABLE]


def test_minimum_age(test_settings: Settings) -> None:
    met = test_settings.model_copy(update={"toolhub_store_min_age_hours": 2})
    not_met = test_settings.model_copy(update={"toolhub_store_min_age_hours": 3})
    assert _codes(_candidate(), met) == []
    assert _codes(_candidate(), not_met) == [InstallBlock.PACKAGE_TOO_NEW]


@pytest.mark.parametrize("published_at", [NOW + timedelta(minutes=1), None])
def test_without_a_minimum_age_the_publishing_time_does_not_matter(
    test_settings: Settings, published_at: datetime | None
) -> None:
    """仓库的时钟比平台快一点，刚发布的版本看起来是「将来」发布的：没有要求等，就照样能装。"""
    candidate = _candidate(published_at=published_at)
    waiting = test_settings.model_copy(update={"toolhub_store_min_age_hours": 1})
    assert test_settings.toolhub_store_min_age_hours == 0
    assert _codes(candidate, test_settings) == []
    assert _codes(candidate, waiting) == [InstallBlock.PACKAGE_TOO_NEW]


def _message(candidate: Candidate, settings: Settings) -> str:
    (reason,) = block_reasons(candidate, settings, NOW)
    return reason.message


def test_revoked_is_not_called_withdrawn(test_settings: Settings) -> None:
    """撤回是发布者收回，吊销是仓库认定有问题：说明不能混。"""
    assert _message(_candidate(status="revoked"), test_settings) == "这个版本已被吊销"
    assert _message(_candidate(status="withdrawn"), test_settings) == "这个版本已撤回"


@pytest.mark.parametrize(
    ("installed", "blocked"),
    [("1.1.9", False), ("1.2.0-rc.1", False), ("1.2.0", True), ("1.10.0", True)],
)
def test_only_newer_versions_can_replace_the_installed_one(
    test_settings: Settings, installed: str, *, blocked: bool
) -> None:
    codes = _codes(replace(_candidate(), installed_version=installed), test_settings)
    assert codes == ([InstallBlock.PACKAGE_ALREADY_INSTALLED] if blocked else [])


def test_reasons_keep_the_documented_order(test_settings: Settings) -> None:
    settings = test_settings.model_copy(update={"toolhub_store_min_age_hours": 24})
    candidate = replace(
        _candidate(status="withdrawn", platform=">=9", risk="L3"),
        index_expires_at=None,
        installed_version="2.0.0",
    )
    expected = [code for code in InstallBlock if code != InstallBlock.PACKAGE_RUNTIME_UNAVAILABLE]
    assert _codes(candidate, settings) == expected


@pytest.mark.parametrize(
    ("specifier", "supported"),
    [(">=1.0,<2", True), ("==1.0.0", True), (">=1.1", False), ("", True), ("latest", False)],
)
def test_platform_specifier(specifier: str, *, supported: bool) -> None:
    mismatch = None if supported else f"要求平台 {specifier}，当前是 1.0.0"
    assert platform_mismatch(specifier) == mismatch


def test_semver_order() -> None:
    """SemVer 2.0 第 11 节里的例子，再加上多位数字。"""
    ordered = [
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-alpha.beta",
        "1.0.0-beta",
        "1.0.0-beta.2",
        "1.0.0-beta.11",
        "1.0.0-rc.1",
        "1.0.0",
        "1.2.0",
        "1.10.0",
        "2.0.0",
    ]
    assert newest_first(sorted(ordered)) == ordered[::-1]
    assert not is_newer("1.0.0", "1.0.0")
    assert (is_prerelease("1.0.0-rc.1"), is_prerelease("1.0.0")) == (True, False)
