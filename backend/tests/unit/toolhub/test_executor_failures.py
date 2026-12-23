"""executor 报的失败怎么说（docs/design/executor-v1.md 10.5）：说明里要看得出代码跑没跑过。

有副作用的代码，没跑过的可以再调一次，可能跑过的要先核对：把后一种说成「暂时不可用」，模型会以为
没有执行，再调一次就做了两遍。
"""

from __future__ import annotations

from types import MappingProxyType

import pytest

from app.toolhub.execution.executor_failures import (
    FailureWording,
    failed_run_result,
    failure_note,
)
from app.toolhub.executor.errors import ExecutorCode

pytestmark = pytest.mark.unit

NOT_RUN = ["SANDBOX_BUSY", "SANDBOX_ERROR", "ISOLATION_UNAVAILABLE", "PACKAGE_INVALID"]
NOT_RUN += ["RUNTIME_UNAVAILABLE"]
MAY_HAVE_RUN = ["RUNNER_ERROR", "EXECUTOR_ERROR", "TIMEOUT"]
OWN_DETAIL = ["CODE_ERROR", "MEMORY_LIMIT", "RESOURCE_LIMIT", "OUTPUT_TOO_LARGE", "OUTPUT_INVALID"]
OWN_DETAIL += ["WORKSPACE_TOO_LARGE"]
SUBJECTS = ["函数", "脚本"]


def _message(code: str, subject: str = "脚本", detail: str | None = "executor 的说明") -> str:
    wording = FailureWording(subject, "执行失败", MappingProxyType({"MEMORY_LIMIT": "内存超限"}))
    return failed_run_result(code, detail, wording, 5).error_message or ""


@pytest.mark.parametrize("subject", SUBJECTS)
@pytest.mark.parametrize("code", NOT_RUN)
def test_failures_before_the_code_starts_say_it_did_not_run(code: str, subject: str) -> None:
    message = _message(code, subject)

    assert message == f"执行服务暂时不可用，{subject}没有运行"
    assert failure_note(code, message) == f"{message}（{code}）"


@pytest.mark.parametrize("subject", SUBJECTS)
@pytest.mark.parametrize("code", MAY_HAVE_RUN)
def test_failures_after_the_code_starts_say_it_may_have_run(code: str, subject: str) -> None:
    message = _message(code, subject)

    assert message.endswith(f"，{subject}可能已经运行过")
    assert "没有运行" not in message


@pytest.mark.parametrize("code", OWN_DETAIL)
def test_other_failures_keep_what_the_executor_said(code: str) -> None:
    """这几种的说明本身就说得清：进程被终止、返回值不合要求、工作区超出上限。"""
    message = _message(code)

    assert message == "executor 的说明"
    assert failure_note(code, message) == message
    assert _message("MEMORY_LIMIT", detail=None) == "内存超限"


def test_every_code_is_accounted_for() -> None:
    """新加的错误码要先想清楚代码跑没跑过，再放进上面的一类。"""
    assert {code.value for code in ExecutorCode} == {*NOT_RUN, *MAY_HAVE_RUN, *OWN_DETAIL}


def test_reasons_left_out_of_the_message_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    """不写进说明的原因，查问题时要用。"""
    for code in ("PACKAGE_INVALID", "RUNNER_ERROR", "MEMORY_LIMIT"):
        _message(code)

    logged = [(vars(record)["error_code"], vars(record)["cause"]) for record in caplog.records]
    assert logged == [("PACKAGE_INVALID", "executor 的说明"), ("RUNNER_ERROR", "executor 的说明")]
