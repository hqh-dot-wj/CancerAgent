"""审核策略（docs/design/store-v1.md 4.5 第 3 步）：检查通过的版本要不要人工审核，为什么。

- all（默认）：每个版本都审，原因里有 policy；risk 策略会命中的原因也列出来，给审核员参考；
- risk：命中任一条才审，否则直接签名。
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.enums import ReviewReason, RiskLevel

type ReviewPolicy = Literal["all", "risk"]

_HIGH_RISK = frozenset({RiskLevel.L2, RiskLevel.L3})
_WILDCARD = "*."
_PERCENT = 100


@dataclass(frozen=True, slots=True)
class ReviewFacts:
    """previously_rejected：仓库人员驳回过这个版本号，包括吊销整个包、整个发布者时跟着驳回的。

    permissions_expanded 是和上一个已发布版本比；没有上一个版本时为假。
    """

    version_id: str
    risk: str
    network: Sequence[str]
    new_publisher: bool
    publisher_disabled: bool
    previously_rejected: bool
    permissions_expanded: bool
    has_warnings: bool


def is_sampled(version_id: str, percent: int) -> bool:
    """按版本 id 的 SHA-256 取模，同一个版本不管算几次结果都一样。"""
    digest = hashlib.sha256(version_id.encode()).digest()
    return int.from_bytes(digest) % _PERCENT < percent


def review_reasons(
    facts: ReviewFacts, *, policy: ReviewPolicy, l1_sample_percent: int
) -> list[ReviewReason]:
    """为空就是不用人工审核。"""
    sampled = facts.risk == RiskLevel.L1 and is_sampled(facts.version_id, l1_sample_percent)
    hits = {
        ReviewReason.POLICY: policy == "all",
        ReviewReason.NEW_PUBLISHER: facts.new_publisher,
        ReviewReason.PUBLISHER_DISABLED: facts.publisher_disabled,
        ReviewReason.PREVIOUSLY_REJECTED: facts.previously_rejected,
        ReviewReason.HIGH_RISK: facts.risk in _HIGH_RISK,
        ReviewReason.PERMISSIONS_EXPANDED: facts.permissions_expanded,
        ReviewReason.CHECK_WARNING: facts.has_warnings,
        ReviewReason.WILDCARD_DOMAIN: any(host.startswith(_WILDCARD) for host in facts.network),
        ReviewReason.SAMPLED: sampled,
    }
    return [reason for reason, hit in hits.items() if hit]
