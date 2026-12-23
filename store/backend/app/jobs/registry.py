"""任务类别 → 处理函数。"""

from __future__ import annotations

from collections.abc import Mapping

from app.checker.job import handle_check_version
from app.enums import JobKind
from app.jobs.context import JobHandler
from app.publishers.verification import handle_verify_namespace
from app.tuf.job import handle_publish_changes, handle_resign

HANDLERS: Mapping[JobKind, JobHandler] = {
    JobKind.CHECK_VERSION: handle_check_version,
    JobKind.PUBLISH_CHANGES: handle_publish_changes,
    JobKind.RESIGN: handle_resign,
    JobKind.VERIFY_NAMESPACE: handle_verify_namespace,
}
