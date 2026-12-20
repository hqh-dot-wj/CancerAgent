"""内存审计接收器：测试里替换 get_audit_sink，断言记录了哪些审计事件。"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.core.audit import AuditEvent, AuditLogTable, build_audit_row


@dataclass
class MemoryAuditSink:
    """record 进 rows（同事务语义），record_detached / record_denied 进 detached_rows。"""

    rows: list[AuditLogTable] = field(default_factory=list)
    detached_rows: list[AuditLogTable] = field(default_factory=list)
    denied_keys: set[str] = field(default_factory=set)

    async def record(self, event: AuditEvent) -> None:
        self.rows.append(build_audit_row(event))

    async def record_detached(self, event: AuditEvent) -> None:
        self.detached_rows.append(build_audit_row(event))

    async def record_denied(self, event: AuditEvent, *, throttle_key: str) -> None:
        if throttle_key in self.denied_keys:
            return
        self.denied_keys.add(throttle_key)
        self.detached_rows.append(build_audit_row(event))

    def all_rows(self) -> list[AuditLogTable]:
        return [*self.rows, *self.detached_rows]

    def actions(self) -> list[str]:
        return [row.action for row in self.all_rows()]
