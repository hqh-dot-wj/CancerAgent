"""技能会话留多久（docs/design/store-v1.md 10.1）。读写工作区的流程要库，在
tests/integration/test_toolhub_skill_calls_pg.py。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.config import Settings
from app.toolhub.skills.sessions import session_retention

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("minutes", [60, 10080, 43200])
def test_a_session_outlives_the_longest_wait(test_settings: Settings, minutes: int) -> None:
    """跟着「最多能等多久」的设置走，调大了工作区也不会先过期；多留的一天盖过一次运行最长的时间。"""
    settings = test_settings.model_copy(update={"runtime_pending_timeout_max_minutes": minutes})
    longest_run = max(settings.runtime_chat_timeout_seconds, settings.runtime_task_timeout_seconds)

    margin = session_retention(settings) - timedelta(minutes=minutes)

    assert margin == timedelta(days=1)
    assert margin > timedelta(seconds=longest_run)
