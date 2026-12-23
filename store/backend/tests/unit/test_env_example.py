"""环境变量模板 .env.example 和设置对得上：名字都有人读，照抄就能启动，写出来的默认值没有过时。"""

from __future__ import annotations

from pathlib import Path

import pytest
from dotenv import dotenv_values

from app.checker.settings import CheckerSettings
from app.config import StoreSettings

pytestmark = pytest.mark.unit

EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"
PREFIX = "STORE_"
# uvicorn 读的，不在设置里
READ_BY_UVICORN = {"FORWARDED_ALLOW_IPS"}
# 模板里给的是开发环境的值，本来就和默认值不同
DEV_VALUES = {
    "database_url",
    "session_secret_key",
    "s3_access_key",
    "s3_secret_key",
    "checker_skip",
}


def _fields() -> set[str]:
    return set(StoreSettings.model_fields) | set(CheckerSettings.model_fields)


@pytest.fixture(autouse=True)
def _no_ambient_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """环境变量比 .env 优先：清掉本机设过的，只看模板。"""
    for name in _fields():
        monkeypatch.delenv(PREFIX + name.upper(), raising=False)


def test_every_name_is_a_setting() -> None:
    names = set(dotenv_values(EXAMPLE)) - READ_BY_UVICORN
    assert {name.removeprefix(PREFIX).lower() for name in names} <= _fields()


def test_example_loads_and_repeats_the_defaults() -> None:
    listed = {name.removeprefix(PREFIX).lower() for name in dotenv_values(EXAMPLE)}
    for model in (StoreSettings, CheckerSettings):
        loaded = model(_env_file=EXAMPLE)
        for name, field in model.model_fields.items():
            if name in listed and name not in DEV_VALUES:
                assert getattr(loaded, name) == field.default, name


def test_example_leaves_the_signers_for_the_worker_to_ask_for() -> None:
    problems = StoreSettings(_env_file=EXAMPLE).worker_problems()
    assert problems == [
        "缺少 STORE_TUF_SNAPSHOT_SIGNER",
        "缺少 STORE_TUF_TARGETS_SIGNER",
        "缺少 STORE_TUF_TIMESTAMP_SIGNER",
    ]
