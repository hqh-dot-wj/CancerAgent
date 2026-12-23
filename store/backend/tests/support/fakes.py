"""DNS、检查器和签名器的假实现。"""

from __future__ import annotations

from securesystemslib.signer import CryptoSigner, Key, Signer

from app.checker.contracts import CheckerResult, CheckReport, InspectedOut
from app.enums import CheckResult, TufRole
from app.ids import utcnow
from app.publishers.dns import DnsLookupError

ONLINE_ROLES = (TufRole.TARGETS, TufRole.SNAPSHOT, TufRole.TIMESTAMP)


class FakeTxtResolver:
    """records 是名字 → TXT 值；fail 为真时模拟超时。"""

    def __init__(self) -> None:
        self.records: dict[str, list[str]] = {}
        self.fail = False
        self.queries: list[str] = []

    async def txt(self, name: str) -> list[str]:
        self.queries.append(name)
        if self.fail:
            raise DnsLookupError("模拟超时")
        return self.records.get(name, [])


def checker_result(
    checker: str = "structure", result: CheckResult = CheckResult.PASSED
) -> CheckerResult:
    now = utcnow()
    return CheckerResult(
        checker=checker, checker_version="1", result=result, started_at=now, finished_at=now
    )


class FakeCheckRunner:
    """返回 report；error 不为空时抛它。packages 记下收到的制品。"""

    def __init__(self, report: CheckReport | None = None) -> None:
        self.report = report
        self.error: Exception | None = None
        self.packages: list[bytes] = []

    async def run(self, package: bytes) -> CheckReport:
        self.packages.append(package)
        if self.error is not None:
            raise self.error
        if self.report is None:
            raise AssertionError("测试没有给 FakeCheckRunner 设置报告")
        return self.report


def passing_report(inspected: InspectedOut) -> CheckReport:
    return CheckReport(results=[checker_result()], inspected=inspected)


class MemorySigners:
    """三把现生成的在线密钥，和 SignerProvider 的接口一样；公钥不符时抛异常。"""

    def __init__(self) -> None:
        self.keys = {role: CryptoSigner.generate_ecdsa() for role in ONLINE_ROLES}

    def public_keys(self) -> dict[TufRole, Key]:
        return {role: signer.public_key for role, signer in self.keys.items()}

    def signer(self, role: TufRole, public_key: Key) -> Signer:
        signer = self.keys[role]
        if signer.public_key.keyid != public_key.keyid:
            raise ValueError(f"{role} 的私钥和 root 里的公钥对不上")
        return signer
