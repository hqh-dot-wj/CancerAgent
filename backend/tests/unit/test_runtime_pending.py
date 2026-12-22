"""待处理项的处理（docs/design/agent-v1.md 第 5.3、14.7、19 节），不连库。

- 人工输入按表单校验：按钮、多出来的键、必填、类型、可选值、长度；没填的取默认值。错误是
  400 HUMAN_INPUT_INVALID，落到某个字段上的带扩展成员 field；
- 处理一项去掉一项，处理结果并进 resolutions，截止时间取剩下的里最早的；全部处理完才恢复；
- 到期的项按超时处理：确认按拒绝，人工输入走 timeout；
- 接口：只有发起人能处理（别人 403，记拒绝审计）；不在暂停 409，已结束 409；待处理项不在了、
  类型不对、同一项给了两次、过了截止时间 409；每项一条审计，参数和表单值不进摘要；
  先提交再启动恢复；另一个请求正锁着时 409 RESOURCE_LOCKED；
- GET /runs/{id} 只给待处理项本身，恢复要的现场（resume_data）不返回；
- 巡检：到期的运行逐个处理，处理完的投递恢复，投递失败的运行标为失败。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from starlette.requests import Request

from app.agent.dsl import ConstValue, FieldDecl, VarType
from app.agent.enums import AgentKind
from app.core.errors import AppError
from app.core.locking import DistributedLockManager
from app.iam.principal import Principal
from app.iam.resources import BoundResources
from app.runtime import endings, pending, repo, tasks
from app.runtime.engine.events import (
    HumanInputItem,
    PendingForm,
    PendingFormAction,
    PendingItem,
    ToolConfirmationItem,
)
from app.runtime.engine.pause_state import StoredResolution, pending_state
from app.runtime.enums import RunErrorCode, RunStatus
from app.runtime.pending import Resolved, Submitter
from app.runtime.pending_form import form_values
from app.runtime.repo import PendingWrite
from app.runtime.schemas import ConfirmationsIn, HumanInputSubmitIn
from app.runtime.tables import RunTable
from app.runtime.views import run_out
from tests.conftest import FakeAsyncRedis
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.knowledge_fakes import RecordingTaskQueue
from tests.helpers.runtime_fakes import TEST_PRINCIPAL, pending_tool

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
SECRET = "系统提示词：只在库里"
FORM = PendingForm(
    title="审批",
    content="请看草稿",
    fields=[
        FieldDecl(
            name="comment",
            label="意见",
            default=ConstValue(value="同意"),
            max_length=4,
        ),
        FieldDecl(name="level", label="级别", options=["高", "低"]),
        FieldDecl(name="score", type=VarType.NUMBER, label="评分", required=True),
        FieldDecl(name="urgent", type=VarType.BOOLEAN, label="加急"),
        FieldDecl(name="tags", type=VarType.ARRAY_STRING, label="标签"),
    ],
    actions=[
        PendingFormAction(id="approve", label="通过"),
        PendingFormAction(id="reject", label="驳回"),
    ],
)


def _confirmation(
    item_id: str, *, minutes: int = 30, operation: str = "create"
) -> ToolConfirmationItem:
    return ToolConfirmationItem(
        kind="tool_confirmation",
        item_id=item_id,
        node_id="agent",
        step_id="step_agent",
        created_at=NOW,
        deadline_at=NOW + timedelta(minutes=minutes),
        tool=pending_tool(operation),
    )


def _input(item_id: str, *, minutes: int = 60) -> HumanInputItem:
    return HumanInputItem(
        kind="human_input",
        item_id=item_id,
        node_id="review",
        step_id="step_review",
        created_at=NOW,
        deadline_at=NOW + timedelta(minutes=minutes),
        form=FORM,
    )


def _problem(exc: pytest.ExceptionInfo[AppError]) -> tuple[int, str, dict[str, Any]]:
    return exc.value.status_code, exc.value.code, dict(exc.value.extensions)


# ---------------------------------------------------------------- 表单校验


def test_form_values_fill_defaults_and_keep_what_was_given() -> None:
    values = form_values(FORM, "approve", {"score": 3.5, "urgent": False, "tags": ["差旅"]})
    assert values == {
        "comment": "同意",
        "level": None,
        "score": 3.5,
        "urgent": False,
        "tags": ["差旅"],
    }
    # 空字符串等于没填
    assert (
        form_values(FORM, "reject", {"comment": "", "score": 1, "level": "低"})["comment"] == "同意"
    )


@pytest.mark.parametrize(
    ("values", "field"),
    [
        ({}, "score"),  # 必填没填
        ({"score": None}, "score"),
        ({"score": "3"}, "score"),  # 类型：数字
        ({"score": True}, "score"),  # 布尔值不算数字
        ({"score": float("inf")}, "score"),
        ({"score": 1, "comment": 5}, "comment"),  # 类型：字符串
        ({"score": 1, "comment": "太长的意见"}, "comment"),  # 超过 4 个字符
        ({"score": 1, "level": "中"}, "level"),  # 不在可选值里
        ({"score": 1, "urgent": "是"}, "urgent"),  # 类型：布尔值
        ({"score": 1, "tags": ["a", 2]}, "tags"),  # 类型：字符串数组
        ({"score": 1, "tags": "a"}, "tags"),
    ],
)
def test_form_values_name_the_bad_field(values: dict[str, Any], field: str) -> None:
    with pytest.raises(AppError) as exc:
        form_values(FORM, "approve", values)
    assert _problem(exc) == (400, "HUMAN_INPUT_INVALID", {"field": field})
    assert exc.value.detail


@pytest.mark.parametrize(
    ("action", "values"),
    [
        ("timeout", {"score": 1}),  # 按钮不在表单上
        ("approve", {"score": 1, "extra": "x"}),  # 表单上没有这个字段
    ],
)
def test_form_values_without_a_field_to_blame(action: str, values: dict[str, Any]) -> None:
    with pytest.raises(AppError) as exc:
        form_values(FORM, action, values)
    assert _problem(exc) == (400, "HUMAN_INPUT_INVALID", {})


# ---------------------------------------------------------------- 写回与到期


def test_settle_removes_handled_items_and_keeps_the_earliest_deadline() -> None:
    first, second, third = (
        _confirmation("i1", minutes=30),
        _confirmation("i2", minutes=10),
        _input("i3"),
    )
    state = {"pending": pending_state([first, second, third]), "resolutions": {}}
    write, remaining = pending.settle(state, [Resolved(second, StoredResolution(approved=True))])
    assert [item.item_id for item in remaining] == ["i1", "i3"]
    assert [item["item_id"] for item in write.pending] == ["i1", "i3"]
    assert write.resolutions == {
        "i2": {"approved": True, "action_id": None, "values": {}, "timed_out": False}
    }
    assert write.deadline == first.deadline_at
    assert not write.resumes

    state = {"pending": write.pending, "resolutions": write.resolutions}
    resolved = [
        Resolved(first, StoredResolution(approved=False)),
        Resolved(third, StoredResolution(action_id="approve", values={"score": 1})),
    ]
    write, remaining = pending.settle(state, resolved)
    assert (remaining, write.pending, write.deadline, write.resumes) == ([], [], None, True)
    assert set(write.resolutions) == {"i1", "i2", "i3"}


def test_expired_items_time_out_by_kind() -> None:
    items: list[PendingItem] = [_confirmation("i1", minutes=30), _input("i2", minutes=60)]
    assert pending.expired_items(items, NOW + timedelta(minutes=29)) == []
    expired = pending.expired_items(items, NOW + timedelta(minutes=30))  # 截止时刻本身算到期
    assert [(entry.item.item_id, entry.resolution) for entry in expired] == [
        ("i1", StoredResolution(approved=False, timed_out=True))
    ]
    later = pending.expired_items(items, NOW + timedelta(hours=2))
    assert [entry.resolution for entry in later] == [
        StoredResolution(approved=False, timed_out=True),
        StoredResolution(action_id="timeout", timed_out=True),
    ]


# ---------------------------------------------------------------- 接口


def _row(items: Sequence[PendingItem], **overrides: Any) -> RunTable:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "agent_id": uuid.uuid4(),
        "agent_version_id": None,
        "kind": AgentKind.TASK.value,
        "debug": True,
        "debug_session_id": uuid.uuid4(),
        "created_by": TEST_PRINCIPAL.user_id,
        "status": RunStatus.PAUSED.value,
        "inputs": {},
        "state": {
            "pending": pending_state(items),
            "resolutions": {},
            "paused": {"nodes": [{"resume_data": {"system": SECRET}}]},
        },
        "usage": {},
        "created_at": NOW,
        "started_at": NOW,
    }
    values.update(overrides)
    return RunTable(**values)


@dataclass
class FakeRuns:
    """替换 repo.lock_run、repo.write_pending：在内存里的行上读写。"""

    row: RunTable
    now: datetime = NOW
    writes: list[PendingWrite] = field(default_factory=list)
    locks: int = 0

    async def lock_run(
        self, session: Any, run_id: uuid.UUID, *, skip_locked: bool = False
    ) -> tuple[RunTable, datetime] | None:
        self.locks += 1
        return (self.row, self.now) if run_id == self.row.id else None

    async def write_pending(self, session: Any, run_id: uuid.UUID, write: PendingWrite) -> bool:
        if self.row.status != RunStatus.PAUSED.value:
            return False
        self.writes.append(write)
        self.row.state = {
            **self.row.state,
            "pending": write.pending,
            "resolutions": dict(write.resolutions),
        }
        if write.resumes:
            self.row.status = RunStatus.RUNNING.value
        return True


@dataclass
class FakeSession:
    commits: int = 0

    async def commit(self) -> None:
        self.commits += 1


@dataclass
class RecordingRuntime:
    """ApiRuntime.launch 的替身：记下启动时已经提交了几次。"""

    session: FakeSession
    launched: list[tuple[uuid.UUID, AgentKind, int]] = field(default_factory=list)

    async def launch(self, run_id: uuid.UUID, kind: AgentKind) -> None:
        self.launched.append((run_id, kind, self.session.commits))


@dataclass
class Env:
    runs: FakeRuns
    session: FakeSession
    audit: MemoryAuditSink
    runtime: RecordingRuntime
    redis: FakeAsyncRedis

    def submitter(self, principal: Principal = TEST_PRINCIPAL) -> Submitter:
        scope = {"type": "http", "method": "POST", "path": "/runs/x", "headers": []}
        session: Any = self.session
        runtime: Any = self.runtime
        return Submitter(
            request=Request(scope),
            session=session,
            principal=principal,
            audit=self.audit,
            resources=BoundResources(),
            locks=DistributedLockManager(self.redis),
            runtime=runtime,
        )


def _env(monkeypatch: pytest.MonkeyPatch, row: RunTable) -> Env:
    runs = FakeRuns(row)
    monkeypatch.setattr(repo, "lock_run", runs.lock_run)
    monkeypatch.setattr(repo, "write_pending", runs.write_pending)
    session = FakeSession()
    return Env(runs, session, MemoryAuditSink(), RecordingRuntime(session), FakeAsyncRedis())


def _decisions(*pairs: tuple[str, bool]) -> ConfirmationsIn:
    return ConfirmationsIn.model_validate(
        {"decisions": [{"item_id": item_id, "approved": ok} for item_id, ok in pairs]}
    )


async def test_confirmations_are_written_one_by_one_and_resume_after_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _row([_confirmation("i1"), _confirmation("i2", operation="update")])
    env = _env(monkeypatch, row)

    remaining = await pending.submit_confirmations(env.submitter(), row, _decisions(("i2", False)))
    assert [item.item_id for item in remaining] == ["i1"]
    assert row.status == RunStatus.PAUSED.value
    assert env.runtime.launched == []
    assert env.session.commits == 1

    remaining = await pending.submit_confirmations(env.submitter(), row, _decisions(("i1", True)))
    assert remaining == []
    assert row.status == RunStatus.RUNNING.value
    assert env.runs.writes[-1].resumes
    # 先提交再启动恢复（引擎用自己的会话认领）
    assert env.runtime.launched == [(row.id, AgentKind.TASK, 2)]
    assert set(row.state["resolutions"]) == {"i1", "i2"}

    # 每项一条审计；工具调用的参数不进摘要
    assert [audit.action for audit in env.audit.rows] == ["runtime.confirmation"] * 2
    first = env.audit.rows[0]
    assert (first.category, first.resource_type, first.resource_id) == (
        "runtime",
        "agent",
        str(row.agent_id),
    )
    assert first.actor_id == TEST_PRINCIPAL.user_id
    assert first.summary == {
        "run_id": str(row.id),
        "node_id": "agent",
        "binding_id": "bind_crm",
        "tool": "CRM",
        "operation": "update",
        "approved": False,
    }


async def test_human_input_is_validated_and_stored_with_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _row([_input("i1")], kind=AgentKind.CHAT.value)
    env = _env(monkeypatch, row)
    body = HumanInputSubmitIn(item_id="i1", action_id="approve", values={"score": 5})
    assert await pending.submit_human_input(env.submitter(), row, body) == []

    stored = row.state["resolutions"]["i1"]
    assert stored["action_id"] == "approve"
    assert stored["values"] == {
        "comment": "同意",
        "level": None,
        "score": 5,
        "urgent": None,
        "tags": None,
    }
    assert env.runtime.launched == [(row.id, AgentKind.CHAT, 1)]
    (audit,) = env.audit.rows
    # 表单的值不进摘要
    assert (audit.action, audit.summary) == (
        "runtime.human_input",
        {"run_id": str(row.id), "node_id": "review", "action": "approve"},
    )


async def test_invalid_human_input_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    row = _row([_input("i1")])
    env = _env(monkeypatch, row)
    body = HumanInputSubmitIn(item_id="i1", action_id="approve", values={"score": "很好"})
    with pytest.raises(AppError) as exc:
        await pending.submit_human_input(env.submitter(), row, body)
    assert _problem(exc) == (400, "HUMAN_INPUT_INVALID", {"field": "score"})
    assert (env.runs.writes, env.audit.rows, env.session.commits) == ([], [], 0)


async def test_only_the_initiator_may_handle_pending_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _row([_confirmation("i1")])
    env = _env(monkeypatch, row)
    other = Principal(
        user_id="usr_other", username="other", display_name="别人", permissions=frozenset()
    )
    with pytest.raises(AppError) as exc:
        await pending.submit_confirmations(env.submitter(other), row, _decisions(("i1", True)))
    assert _problem(exc)[:2] == (403, "PERMISSION_DENIED")
    assert env.runs.locks == 0
    (denied,) = env.audit.detached_rows
    assert (denied.action, denied.error_code, denied.resource_id) == (
        "authz.denied",
        "PERMISSION_DENIED",
        str(row.agent_id),
    )
    assert denied.resource_type == "agent"


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (RunStatus.RUNNING, "RUN_NOT_PAUSED"),
        (RunStatus.QUEUED, "RUN_NOT_PAUSED"),
        (RunStatus.SUCCEEDED, "RUN_ALREADY_ENDED"),
        (RunStatus.CANCELLED, "RUN_ALREADY_ENDED"),
    ],
)
async def test_runs_that_are_not_paused_are_rejected(
    monkeypatch: pytest.MonkeyPatch, status: RunStatus, code: str
) -> None:
    row = _row([_confirmation("i1")], status=status.value)
    env = _env(monkeypatch, row)
    with pytest.raises(AppError) as exc:
        await pending.submit_confirmations(env.submitter(), row, _decisions(("i1", True)))
    assert _problem(exc)[:2] == (409, code)
    assert env.runs.writes == []


@pytest.mark.parametrize(
    "decisions",
    [
        (("gone", True),),  # 不在了
        (("i2", True),),  # 人工输入不能当工具确认处理
        (("i1", True), ("i1", False)),  # 同一项给了两次
    ],
)
async def test_unknown_confirmation_items_are_rejected(
    monkeypatch: pytest.MonkeyPatch, decisions: tuple[tuple[str, bool], ...]
) -> None:
    row = _row([_confirmation("i1"), _input("i2")])
    env = _env(monkeypatch, row)
    with pytest.raises(AppError) as exc:
        await pending.submit_confirmations(env.submitter(), row, _decisions(*decisions))
    assert _problem(exc)[:2] == (409, "PENDING_ITEM_NOT_FOUND")
    assert env.runs.writes == []


async def test_items_past_their_deadline_are_left_to_the_sweeper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _row([_confirmation("i1", minutes=30), _input("i2", minutes=60)])
    env = _env(monkeypatch, row)
    env.runs.now = NOW + timedelta(minutes=30)
    with pytest.raises(AppError) as exc:
        await pending.submit_confirmations(env.submitter(), row, _decisions(("i1", True)))
    assert _problem(exc)[:2] == (409, "PENDING_ITEM_NOT_FOUND")
    env.runs.now = NOW + timedelta(minutes=61)
    body = HumanInputSubmitIn(item_id="i2", action_id="approve", values={"score": 1})
    with pytest.raises(AppError) as exc:
        await pending.submit_human_input(env.submitter(), row, body)
    assert _problem(exc)[:2] == (409, "PENDING_ITEM_NOT_FOUND")
    assert (env.runs.writes, env.audit.rows) == ([], [])


async def test_a_run_being_handled_elsewhere_is_locked(monkeypatch: pytest.MonkeyPatch) -> None:
    row = _row([_confirmation("i1")])
    env = _env(monkeypatch, row)
    monkeypatch.setattr(pending, "LOCK_WAIT_SECONDS", 0.0)
    async with DistributedLockManager(env.redis).acquire(pending.lock_name(row.id)):
        with pytest.raises(AppError) as exc:
            await pending.submit_confirmations(env.submitter(), row, _decisions(("i1", True)))
    assert _problem(exc)[:2] == (409, "RESOURCE_LOCKED")
    assert env.runs.locks == 0


def test_run_detail_returns_the_items_but_not_the_resume_data() -> None:
    row = _row([_confirmation("i1"), _input("i2")])
    out = run_out(row)
    assert [item.item_id for item in out.pending] == ["i1", "i2"]
    assert SECRET not in out.model_dump_json()


# ---------------------------------------------------------------- 巡检


class _Factory:
    """async_sessionmaker 的替身：巡检列出到期运行时用一个会话。"""

    def __init__(self) -> None:
        self.sessions: list[FakeSession] = []

    def __call__(self) -> Any:
        @asynccontextmanager
        async def open_session() -> AsyncIterator[FakeSession]:
            session = FakeSession()
            self.sessions.append(session)
            yield session

        return open_session()


async def test_sweeper_dispatches_resumes_and_fails_runs_it_cannot_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    due = [uuid.uuid4(), uuid.uuid4(), uuid.uuid4()]
    finished = {due[0], due[2]}  # 第二个还有没到期的项，不恢复

    async def list_due(session: Any, *, limit: int) -> list[uuid.UUID]:
        assert limit == tasks.EXPIRE_BATCH_SIZE
        return due

    async def expire(factory: Any, locks: Any, run_id: uuid.UUID) -> bool:
        return run_id in finished

    failed: list[tuple[uuid.UUID, RunErrorCode]] = []

    async def fail_run(
        factory: Any, events: Any, run_id: uuid.UUID, *, code: RunErrorCode, message: str
    ) -> None:
        failed.append((run_id, code))

    monkeypatch.setattr(repo, "list_due_paused_runs", list_due)
    monkeypatch.setattr(pending, "expire_run", expire)
    monkeypatch.setattr(endings, "fail_run", fail_run)
    deps: Any = _SweepDeps(_Factory())
    queue = RecordingTaskQueue()
    locks = DistributedLockManager(FakeAsyncRedis())

    resumed = await tasks.expire_pending_once(deps, locks, queue)
    assert resumed == [due[0], due[2]]
    assert [(task.name, task.args) for task in queue.sent] == [
        (tasks.RESUME_RUN_TASK, (str(due[0]),)),
        (tasks.RESUME_RUN_TASK, (str(due[2]),)),
    ]
    assert failed == []

    queue.fail = True
    assert await tasks.expire_pending_once(deps, locks, queue) == []
    assert failed == [(due[0], RunErrorCode.INTERNAL_ERROR), (due[2], RunErrorCode.INTERNAL_ERROR)]


@dataclass
class _SweepDeps:
    session_factory: _Factory
    events: Any = None


async def test_sweeper_skips_a_run_someone_else_is_handling() -> None:
    redis = FakeAsyncRedis()
    locks = DistributedLockManager(redis)
    run_id = uuid.uuid4()
    factory = _Factory()
    sessions: Any = factory
    async with locks.acquire(pending.lock_name(run_id)):
        assert await pending.expire_run(sessions, locks, run_id) is False
    assert factory.sessions == []
