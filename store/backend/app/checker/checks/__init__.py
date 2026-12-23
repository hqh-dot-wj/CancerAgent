"""八项检查，每项一个模块（docs/design/store-v1.md 4.6）。CHECKS 是结构通过以后依次跑的七项。"""

from __future__ import annotations

from app.checker.base import Checker
from app.checker.checks import code, guarddog, license, runtime, secrets, skill_scan, text

CHECKS: tuple[Checker, ...] = (
    runtime.CHECKER,
    code.CHECKER,
    guarddog.CHECKER,
    secrets.CHECKER,
    text.CHECKER,
    skill_scan.CHECKER,
    license.CHECKER,
)
