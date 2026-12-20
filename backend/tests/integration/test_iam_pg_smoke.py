"""冒烟：集成夹具能连上真实 PostgreSQL，并按元数据建出 IAM 表。"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.mark.integration
async def test_pg_fixture_creates_iam_tables(pg_session: AsyncSession) -> None:
    rows = await pg_session.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    )
    tables = {row[0] for row in rows}
    assert {"app_user", "user_group_closure", "role_binding", "resource_grant"} <= tables
