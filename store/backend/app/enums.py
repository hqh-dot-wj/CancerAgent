"""仓库的枚举（docs/design/store-v1.md 第 4 节）。表里的枚举列按这里的取值写 CHECK 约束。"""

from __future__ import annotations

from enum import StrEnum


class AccountKind(StrEnum):
    """两类账号，一个账号不能同时是两者。"""

    STAFF = "staff"
    PUBLISHER = "publisher"


class StaffRole(StrEnum):
    ADMIN = "admin"
    REVIEWER = "reviewer"


class ActiveStatus(StrEnum):
    """账号、发布者的状态。"""

    ACTIVE = "active"
    DISABLED = "disabled"


class LinkPurpose(StrEnum):
    """一次性链接：仓库人员第一次设置密码，或者重置密码。"""

    SETUP = "setup"
    RESET = "reset"


class MemberRole(StrEnum):
    OWNER = "owner"
    MEMBER = "member"


class NamespaceStatus(StrEnum):
    PENDING = "pending"
    VERIFIED = "verified"
    REVOKED = "revoked"


class PackageType(StrEnum):
    FUNCTION = "function"
    SKILL = "skill"


class VersionStatus(StrEnum):
    """版本的状态（4.5）。"""

    CHECKING = "checking"
    REJECTED = "rejected"
    IN_REVIEW = "in_review"
    SIGNING = "signing"
    PUBLISHED = "published"
    WITHDRAWN = "withdrawn"
    REVOKED = "revoked"


class RiskLevel(StrEnum):
    L0 = "L0"
    L1 = "L1"
    L2 = "L2"
    L3 = "L3"


class CheckResult(StrEnum):
    """一个检查器的结论。error 是检查器出错、超时或没跑，算不通过。"""

    PASSED = "passed"
    WARNING = "warning"
    FAILED = "failed"
    ERROR = "error"


class FindingLevel(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class ReviewReason(StrEnum):
    """要人工审核的原因（4.5 第 3 步）。policy 是策略为 all。"""

    POLICY = "policy"
    NEW_PUBLISHER = "new_publisher"
    PUBLISHER_DISABLED = "publisher_disabled"
    PREVIOUSLY_REJECTED = "previously_rejected"
    HIGH_RISK = "high_risk"
    PERMISSIONS_EXPANDED = "permissions_expanded"
    CHECK_WARNING = "check_warning"
    WILDCARD_DOMAIN = "wildcard_domain"
    SAMPLED = "sampled"


class ReviewDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class RevokeReason(StrEnum):
    MALICIOUS = "malicious"
    VULNERABILITY = "vulnerability"
    POLICY = "policy"
    LEGAL = "legal"
    OTHER = "other"


class JobKind(StrEnum):
    """后台任务（jobs/registry.py 里各有一个处理函数）。

    - check_version：跑自动检查，payload 是 {version_id}；
    - publish_changes：把数据库里的变动（签名中的版本，等着撤回、恢复、吊销的版本）发布成新的
      元数据（5.4），payload 为空，一次合并全部变动；
    - resign：到期前重签（5.4），payload 为空；
    - verify_namespace：查 DNS TXT 记录（4.3），payload 是 {namespace}。
    """

    CHECK_VERSION = "check_version"
    PUBLISH_CHANGES = "publish_changes"
    RESIGN = "resign"
    VERIFY_NAMESPACE = "verify_namespace"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class TufRole(StrEnum):
    ROOT = "root"
    TARGETS = "targets"
    SNAPSHOT = "snapshot"
    TIMESTAMP = "timestamp"


class AuditOutcome(StrEnum):
    SUCCESS = "success"
    DENIED = "denied"
    FAILED = "failed"
