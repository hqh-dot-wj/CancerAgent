"""TOTP 的计算（docs/design/store-v1.md 4.2）：和通用的验证器 App 一致，前后各容一步，不能重放。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, unquote, urlsplit

import pyotp
import pytest

from app.accounts.totp import match_step, new_secret, provisioning_uri

pytestmark = pytest.mark.unit
# RFC 6238 附录 B 的测试密钥 12345678901234567890
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
STEP = timedelta(seconds=30)
NOW = datetime(2026, 1, 1, 12, 0, 10, tzinfo=UTC)


def _code(secret: str, at: datetime) -> str:
    return pyotp.TOTP(secret).at(at)


@pytest.mark.parametrize(
    ("seconds", "code"), [(59, "287082"), (1111111109, "081804"), (20000000000, "353130")]
)
def test_matches_rfc_6238_vectors(seconds: int, code: str) -> None:
    now = datetime.fromtimestamp(seconds, tz=UTC)
    assert match_step(RFC_SECRET, code, now=now) == seconds // 30


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_accepts_one_step_of_clock_drift(offset: int) -> None:
    current = match_step(RFC_SECRET, _code(RFC_SECRET, NOW), now=NOW)
    assert current is not None
    drifted = _code(RFC_SECRET, NOW + offset * STEP)
    assert match_step(RFC_SECRET, drifted, now=NOW) == current + offset


@pytest.mark.parametrize("offset", [-2, 2])
def test_rejects_codes_two_steps_away(offset: int) -> None:
    assert match_step(RFC_SECRET, _code(RFC_SECRET, NOW + offset * STEP), now=NOW) is None


def test_used_and_older_steps_cannot_be_replayed() -> None:
    used = match_step(RFC_SECRET, _code(RFC_SECRET, NOW), now=NOW)
    for offset in (-1, 0):
        code = _code(RFC_SECRET, NOW + offset * STEP)
        assert match_step(RFC_SECRET, code, now=NOW, last_step=used) is None
    later = _code(RFC_SECRET, NOW + STEP)
    assert match_step(RFC_SECRET, later, now=NOW, last_step=used) is not None


def test_secret_is_random_and_goes_into_the_uri() -> None:
    secret = new_secret()
    assert secret != new_secret()
    uri = urlsplit(provisioning_uri(secret, email="owner@store.test", issuer="Agent Store"))
    assert (uri.scheme, uri.netloc) == ("otpauth", "totp")
    assert unquote(uri.path) == "/Agent Store:owner@store.test"
    assert parse_qs(uri.query) == {"secret": [secret], "issuer": ["Agent Store"]}
