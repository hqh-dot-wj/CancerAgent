"""审核策略（docs/design/store-v1.md 4.5 第 3 步）：每一条原因，以及两种策略的区别。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.checker.policy import ReviewFacts, is_sampled, review_reasons
from app.enums import ReviewReason

pytestmark = pytest.mark.unit

# 老发布者、低风险、没有扩大权限、没有警告：risk 策略下不用审
PLAIN = ReviewFacts(
    version_id="ver_1",
    risk="L0",
    network=(),
    new_publisher=False,
    publisher_disabled=False,
    previously_rejected=False,
    permissions_expanded=False,
    has_warnings=False,
)
CASES = [
    (ReviewReason.NEW_PUBLISHER, {"new_publisher": True}),
    (ReviewReason.PUBLISHER_DISABLED, {"publisher_disabled": True}),
    (ReviewReason.PREVIOUSLY_REJECTED, {"previously_rejected": True}),
    (ReviewReason.HIGH_RISK, {"risk": "L2"}),
    (ReviewReason.HIGH_RISK, {"risk": "L3"}),
    (ReviewReason.PERMISSIONS_EXPANDED, {"permissions_expanded": True}),
    (ReviewReason.CHECK_WARNING, {"has_warnings": True}),
    (ReviewReason.WILDCARD_DOMAIN, {"network": ("api.example.test", "*.example.test")}),
    (ReviewReason.SAMPLED, {"risk": "L1"}),
]


def by_risk(facts: ReviewFacts, percent: int = 100) -> list[ReviewReason]:
    return review_reasons(facts, policy="risk", l1_sample_percent=percent)


def test_plain_version_needs_no_review_under_the_risk_policy() -> None:
    assert by_risk(PLAIN) == []


@pytest.mark.parametrize(("reason", "change"), CASES)
def test_each_reason_alone_is_enough(reason: ReviewReason, change: dict[str, object]) -> None:
    assert by_risk(replace(PLAIN, **change)) == [reason]


def test_all_policy_reviews_everything() -> None:
    assert review_reasons(PLAIN, policy="all", l1_sample_percent=0) == [ReviewReason.POLICY]


@pytest.mark.parametrize(("reason", "change"), CASES)
def test_all_policy_also_lists_what_the_risk_policy_would_say(
    reason: ReviewReason, change: dict[str, object]
) -> None:
    """给审核员参考。"""
    facts = replace(PLAIN, **change)
    found = review_reasons(facts, policy="all", l1_sample_percent=100)
    assert found == [ReviewReason.POLICY, reason]


def test_reasons_add_up() -> None:
    facts = replace(
        PLAIN,
        risk="L3",
        network=("*.example.test",),
        new_publisher=True,
        publisher_disabled=True,
        previously_rejected=True,
        permissions_expanded=True,
        has_warnings=True,
    )
    assert by_risk(facts) == [
        ReviewReason.NEW_PUBLISHER,
        ReviewReason.PUBLISHER_DISABLED,
        ReviewReason.PREVIOUSLY_REJECTED,
        ReviewReason.HIGH_RISK,
        ReviewReason.PERMISSIONS_EXPANDED,
        ReviewReason.CHECK_WARNING,
        ReviewReason.WILDCARD_DOMAIN,
    ]


def test_exact_domain_is_not_a_wildcard() -> None:
    assert by_risk(replace(PLAIN, network=("api.example.test",))) == []


def test_sampling_is_fixed_per_version_and_close_to_the_percentage() -> None:
    """同一个版本重复算，结果一样；一千个版本里大约十分之一。"""
    versions = [f"ver_{number}" for number in range(1000)]
    sampled = [version for version in versions if is_sampled(version, 10)]
    assert sampled == [version for version in versions if is_sampled(version, 10)]
    assert 70 <= len(sampled) <= 130
    # 比例调高，原来抽中的仍然抽中
    assert set(sampled) <= {version for version in versions if is_sampled(version, 20)}


def test_sampling_applies_to_l1_only() -> None:
    for risk in ("L0", "L2"):
        assert ReviewReason.SAMPLED not in by_risk(replace(PLAIN, risk=risk))
    assert by_risk(replace(PLAIN, risk="L1"), percent=0) == []
