"""kb_document.ocr_jobs 的结构：OCR 作业句柄与页映射（docs/design/knowledge-v1.md 第 2.2、4.5 节）。

```json
{"version": 1, "started_at": "2026-12-21T08:00:00+00:00", "next_n": 2, "spent_cny": 0.0,
 "jobs": [{"n": 0, "pages": [3, 7], "handle": {…DocumentParseJobHandle.dump()…}}, …]}
```

- pages：作业内第 i 页（从 0 起）对应原文第 pages[i] 页；n 决定结果对象 parsed/{doc}/ocr/{n}.json，
  只增不复用。要送 OCR 的页里没被任何作业覆盖的，就是还没送出去的页。
- started_at：本轮第一次提交的时间，超时从这里算；每次进入提交任务（新文档、手动重试）重新计时。
- 作业失败、超时收尾时作废失败或没完成的作业，它们的页变回「没送出」，重试时重新提交；
  已成功的作业保留，重试时跳过。作废的作业已经产生的费用记进 spent_cny。

纯数据结构，不碰数据库和网络。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from app.model_hub.domain import AsyncJobStatus, DocumentParseJobHandle

__all__ = ["OCR_JOBS_VERSION", "OcrJob", "OcrJobs"]

logger = logging.getLogger(__name__)

OCR_JOBS_VERSION = 1
COST_DIGITS = 6  # 元保留 6 位小数：浮点累加的尾差不进报告
_TERMINAL = frozenset({AsyncJobStatus.SUCCEEDED, AsyncJobStatus.FAILED})


@dataclass(frozen=True, slots=True)
class OcrJob:
    n: int
    pages: tuple[int, ...]
    handle: DocumentParseJobHandle

    @property
    def status(self) -> AsyncJobStatus:
        return self.handle.status

    def dump(self) -> dict[str, Any]:
        return {"n": self.n, "pages": list(self.pages), "handle": self.handle.dump()}

    @classmethod
    def load(cls, data: Mapping[str, Any]) -> OcrJob:
        pages = tuple(int(page) for page in data["pages"])
        if not pages:
            raise ValueError("作业没有页")
        return cls(int(data["n"]), pages, DocumentParseJobHandle.load(data["handle"]))


def _first_page(job: OcrJob) -> tuple[int, int]:
    return job.pages[0], job.n


@dataclass(frozen=True, slots=True)
class OcrJobs:
    started_at: datetime | None = None
    jobs: tuple[OcrJob, ...] = ()
    next_n: int = 0
    spent_cny: float = 0.0

    @classmethod
    def load(cls, data: Mapping[str, Any] | None) -> OcrJobs:
        """为空时从头开始；格式不对时也从头开始并记日志：记录不可信，只能当作没提交过。"""
        if not data:
            return cls()
        try:
            return cls._parse(data)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            logger.warning("ocr_jobs 格式不对，按没有提交过处理: %s", exc)
            return cls()

    @classmethod
    def _parse(cls, data: Mapping[str, Any]) -> OcrJobs:
        if data.get("version") != OCR_JOBS_VERSION:
            raise ValueError(f"不支持的 ocr_jobs 版本: {data.get('version')}")
        jobs = tuple(OcrJob.load(item) for item in data["jobs"])
        started = data.get("started_at")
        next_n = max(int(data.get("next_n") or 0), max((job.n + 1 for job in jobs), default=0))
        return cls(
            started_at=datetime.fromisoformat(str(started)) if started else None,
            jobs=jobs,
            next_n=next_n,
            spent_cny=float(data.get("spent_cny") or 0.0),
        )

    def dump(self) -> dict[str, Any]:
        return {
            "version": OCR_JOBS_VERSION,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "next_n": self.next_n,
            "spent_cny": self.spent_cny,
            "jobs": [job.dump() for job in self.jobs],
        }

    # ------------------------------------------------------------ 查询

    def ordered(self) -> tuple[OcrJob, ...]:
        """按首页排序：合并时页序就是原文顺序。"""
        return tuple(sorted(self.jobs, key=_first_page))

    def uncovered(self, target: Sequence[int]) -> tuple[int, ...]:
        """要送 OCR、但还没有作业覆盖的页，升序。"""
        covered = {page for job in self.jobs for page in job.pages}
        return tuple(sorted(set(target) - covered))

    def unfinished(self) -> tuple[OcrJob, ...]:
        return tuple(job for job in self.ordered() if job.status not in _TERMINAL)

    def first_failed(self) -> OcrJob | None:
        return next((job for job in self.ordered() if job.status is AsyncJobStatus.FAILED), None)

    def all_succeeded(self, target: Sequence[int]) -> bool:
        succeeded = all(job.status is AsyncJobStatus.SUCCEEDED for job in self.jobs)
        return succeeded and not self.uncovered(target)

    def cost_cny(self) -> float:
        return round(self.spent_cny + sum(job.handle.cost_cny for job in self.jobs), COST_DIGITS)

    def model_names(self) -> str | None:
        """实际出结果的模型；主、备模型都用到时按页序用逗号连起来。"""
        names = dict.fromkeys(job.handle.model_name for job in self.ordered())
        return ",".join(name for name in names if name) or None

    # ------------------------------------------------------------ 变更（返回新对象）

    def restart(self, now: datetime) -> OcrJobs:
        return replace(self, started_at=now)

    def added(self, pages: Sequence[int], handle: DocumentParseJobHandle) -> OcrJobs:
        job = OcrJob(self.next_n, tuple(pages), handle)
        return replace(self, jobs=(*self.jobs, job), next_n=self.next_n + 1)

    def updated(self, n: int, handle: DocumentParseJobHandle) -> OcrJobs:
        jobs = tuple(replace(job, handle=handle) if job.n == n else job for job in self.jobs)
        return replace(self, jobs=jobs)

    def without_failed(self) -> OcrJobs:
        """作业失败收尾：作废失败的作业；还在跑的留着，重试时接着轮询。"""
        return self._keep(lambda job: job.status is not AsyncJobStatus.FAILED)

    def only_succeeded(self) -> OcrJobs:
        """超时收尾：作废所有没成功的作业，重试时重新提交，不会一直等一个卡住的作业。"""
        return self._keep(lambda job: job.status is AsyncJobStatus.SUCCEEDED)

    def dropped(self, n: int) -> OcrJobs:
        """作废第 n 个作业（如再也查不出结果）。"""
        return self._keep(lambda job: job.n != n)

    def _keep(self, keep: Callable[[OcrJob], bool]) -> OcrJobs:
        kept = tuple(job for job in self.jobs if keep(job))
        dropped = sum(job.handle.cost_cny for job in self.jobs if not keep(job))
        return replace(self, jobs=kept, spent_cny=round(self.spent_cny + dropped, COST_DIGITS))
