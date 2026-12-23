"""导入即把全部表注册进 ORM 元数据；迁移和测试用。"""

from __future__ import annotations

from app.accounts import tables as accounts_tables
from app.audit import StoreAuditEventTable
from app.database import StoreBase
from app.jobs import tables as jobs_tables
from app.packages import tables as packages_tables
from app.publishers import tables as publishers_tables
from app.review import tables as review_tables
from app.tuf import tables as tuf_tables

TABLE_MODULES = (
    accounts_tables,
    publishers_tables,
    packages_tables,
    review_tables,
    jobs_tables,
    tuf_tables,
)

__all__ = ["TABLE_MODULES", "StoreAuditEventTable", "StoreBase"]
