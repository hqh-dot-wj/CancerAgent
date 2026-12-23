"""设置的校验：生产环境拒绝开发用的写法（docs/design/store-v1.md 5.6）。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.checker.settings import CheckerSettings
from tests.conftest import make_settings

pytestmark = pytest.mark.unit
KMS = {
    "tuf_targets_signer": "awskms:alias/store-targets",
    "tuf_snapshot_signer": "gcpkms:projects/p/locations/l/keyRings/r/cryptoKeys/k/1",
    "tuf_timestamp_signer": "hv:store-timestamp/1",
}


@pytest.mark.parametrize("uri", ["file2:keys/targets.pem", "gnupg:abc", "/etc/keys/targets.pem"])
def test_prod_refuses_local_signers(uri: str) -> None:
    make_settings(tuf_targets_signer=uri)
    with pytest.raises(ValidationError, match="KMS"):
        make_settings(app_env="prod", **(KMS | {"tuf_targets_signer": uri}))


def test_prod_refuses_insecure_cookie() -> None:
    with pytest.raises(ValidationError, match="HTTPS"):
        make_settings(app_env="prod", session_cookie_secure=False)
    assert make_settings(app_env="prod").cookie_secure() is True
    assert make_settings().cookie_secure() is False


def test_worker_problems_only_matter_to_worker() -> None:
    api_only = make_settings(app_env="prod")
    assert len(api_only.worker_problems()) == 4
    ready = make_settings(app_env="prod", checker_url="http://store-checker:8003", **KMS)
    assert ready.worker_problems() == []


def test_idle_cannot_exceed_ttl() -> None:
    with pytest.raises(ValidationError, match="IDLE"):
        make_settings(session_ttl_seconds=600, session_idle_seconds=601)


@pytest.mark.parametrize(("ttl_hours", "resign_minutes"), [(24, 60), (24, 480), (3, 60), (1, 20)])
def test_timestamp_outlives_a_missed_resign(ttl_hours: int, resign_minutes: int) -> None:
    make_settings(tuf_timestamp_ttl_hours=ttl_hours, tuf_resign_minutes=resign_minutes)


@pytest.mark.parametrize(("ttl_hours", "resign_minutes"), [(24, 481), (2, 60), (1, 60), (12, 720)])
def test_timestamp_that_would_expire_too_soon_is_refused(
    ttl_hours: int, resign_minutes: int
) -> None:
    """有一次没签成就会过期，平台那边会停止安装，所以启动时就报错。"""
    with pytest.raises(ValidationError, match="TUF_TIMESTAMP_TTL_HOURS.*TUF_RESIGN_MINUTES"):
        make_settings(tuf_timestamp_ttl_hours=ttl_hours, tuf_resign_minutes=resign_minutes)


def test_checker_cannot_skip_in_prod() -> None:
    skipped = CheckerSettings(_env_file=None, checker_skip="gitleaks, guarddog")
    assert skipped.checker_skip_set() == {"gitleaks", "guarddog"}
    with pytest.raises(ValidationError, match="STORE_CHECKER_SKIP"):
        CheckerSettings(_env_file=None, app_env="prod", checker_skip="gitleaks")
