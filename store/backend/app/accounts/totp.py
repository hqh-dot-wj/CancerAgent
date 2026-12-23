"""TOTP 的密钥和验证码（docs/design/store-v1.md 4.2）。这里只做计算，读写账号在 two_factor.py。"""

from __future__ import annotations

from datetime import datetime
from hmac import compare_digest

import pyotp

# 手机和服务器的时钟会差一点：前后各容一个时间步（30 秒）
WINDOW_STEPS = 1


def new_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, *, email: str, issuer: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=issuer)


def match_step(
    secret: str, code: str, *, now: datetime, last_step: int | None = None
) -> int | None:
    """验证码是哪个时间步的；不对，或者不比 last_step 新（用过了）时为空。"""
    totp = pyotp.TOTP(secret)
    current = totp.timecode(now)
    steps = range(current - WINDOW_STEPS, current + WINDOW_STEPS + 1)
    unused = [step for step in steps if last_step is None or step > last_step]
    return next((step for step in unused if compare_digest(totp.generate_otp(step), code)), None)
