"""脚本的参数、请求和结果文本（docs/design/store-v1.md 8.1、8.4、10.2、10.4），都是纯函数。

结果的文本是交给模型的：格式、先脱敏再截断、超出的怎么注明，都在这里定住。
"""

from __future__ import annotations

import json

import pytest

from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_KIND_SCRIPT,
    EXECUTION_STATUS_SUCCEEDED,
    ISOLATION_SANDBOX,
    ExecuteRequest,
    WorkspaceChange,
)
from app.toolhub.execution.script_requests import ScriptCode, ScriptInvocation, script_request
from app.toolhub.executor.client import REQUEST_MAX_BYTES
from app.toolhub.executor.errors import ExecutorFailure
from app.toolhub.executor.redact import MARKER, Redactor
from app.toolhub.skills.arguments import script_input
from app.toolhub.skills.errors import SkillArgumentsError
from app.toolhub.skills.results import (
    STDERR_MAX_BYTES,
    STDOUT_MAX_BYTES,
    script_report,
    shown_size,
)
from tests.helpers.toolhub_function_fakes import SECRET_VALUE, failed_reply, ok_reply, stream

pytestmark = pytest.mark.unit

NO_SECRETS = Redactor(())
REDACTOR = Redactor([SECRET_VALUE])
KIB = 1024


def _change(path: str, size: int = 1, kind: str = "added") -> WorkspaceChange:
    return WorkspaceChange(path=path, size=size, kind=kind)


# ---------------------------------------------------------------- 参数


def test_the_arguments_become_args_and_file_contents() -> None:
    given = script_input({"args": ["--in", "数据.csv"], "files": {"data/数据.csv": "a,b\n"}})

    assert given.args == ("--in", "数据.csv")
    assert given.files == {"data/数据.csv": b"a,b\n"}


def test_both_arguments_can_be_left_out() -> None:
    given = script_input({})

    assert (given.args, given.files) == ((), {})


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        ({"args": ["ok", "a\x00b"]}, "args 的第 2 项有 NUL 字符"),
        ({"args": ["长" * 1366]}, "args 的第 1 项超过 4096 字节"),
        ({"args": ["\ud800"]}, "args 的第 1 项有孤立的代理字符"),
        ({"files": {"../a.txt": "x"}}, "files 里的路径 '../a.txt' 有空段、. 或 .."),
        ({"files": {"/workspace/a.txt": "x"}}, "不是相对路径"),
        ({"files": {"tmp": "x"}}, "和临时目录重名"),
        ({"files": {"长" * 86: "x"}}, "有一段超过 255 字节"),
        ({"files": {"a.txt": "\ud800"}}, "files 里 'a.txt' 的内容有孤立的代理字符"),
        ({"files": {"a": "长" * 80_000, "b": "x" * 30_000}}, "files 的内容合计超过 256 KiB"),
    ],
)
def test_a_bad_argument_is_named(arguments: dict[str, object], reason: str) -> None:
    with pytest.raises(SkillArgumentsError) as refused:
        script_input(arguments)

    assert reason in str(refused.value)


# ---------------------------------------------------------------- 请求

CODE = ScriptCode(
    archive=b"package",
    sha256="a" * 64,
    path="scripts/publish.py",
    runtime="python-3.13",
    memory_mb=512,
    allowed_domains=("api.example.com",),
)


def _invocation(**fields: object) -> ScriptInvocation:
    values: dict[str, object] = {
        "args": ("--title", "你好"),
        "timeout_ms": 5000,
        "request_id": "idem-key-0123456789",
        "run_id": "run_1",
        "config": {"region": "cn"},
        "secrets": {"api_key": SECRET_VALUE},
        "workspace": b"snapshot",
    }
    return ScriptInvocation(**(values | fields))


def test_a_script_request_has_what_the_executor_asks_for() -> None:
    request = script_request(CODE, _invocation())

    assert isinstance(request, ExecuteRequest)
    assert (request.kind, request.isolation) == (EXECUTION_KIND_SCRIPT, ISOLATION_SANDBOX)
    assert (request.package, request.package_sha256) == (b"package", "a" * 64)
    assert (request.script, list(request.args)) == ("scripts/publish.py", ["--title", "你好"])
    assert (request.workspace, request.runtime) == (b"snapshot", "python-3.13")
    assert (request.request_id, request.run_id) == ("idem-key-0123456789", "run_1")
    assert json.loads(request.config_json) == {"region": "cn"}
    assert dict(request.secrets) == {"API_KEY": SECRET_VALUE}
    assert list(request.allowed_domains) == ["api.example.com"]
    assert (request.limits.timeout_ms, request.limits.memory_mb) == (5000, 512)
    assert (request.source, request.entry, request.arguments_json) == ("", "", b"")


def test_the_package_and_workspace_do_not_count_toward_one_mib() -> None:
    big = b"x" * REQUEST_MAX_BYTES

    sent = script_request(CODE, _invocation(workspace=big))
    refused = script_request(CODE, _invocation(config={"text": "x" * REQUEST_MAX_BYTES}))

    assert isinstance(sent, ExecuteRequest)
    assert isinstance(refused, ExecutorFailure)
    assert refused.message == "参数和配置合计超过 1 MiB"


# ---------------------------------------------------------------- 结果文本


def test_the_text_lists_the_exit_code_output_and_changes() -> None:
    reply = ok_reply(
        exit_code=0,
        stdout=stream("读到 12 行\n"),
        stderr=stream("warning: slow\n"),
        changes=[
            _change("outputs/weekly.docx", 12_600),
            _change("data.csv", 10, "modified"),
            _change("old.txt", 0, "deleted"),
        ],
    )

    report = script_report(reply, NO_SECRETS)

    assert report.text == (
        "退出码：0\n"
        "标准输出：\n"
        "读到 12 行\n"
        "标准错误：\n"
        "warning: slow\n"
        "工作区的变化：\n"
        "新增 outputs/weekly.docx（12.3 KB）\n"
        "修改 data.csv（10 B）\n"
        "删除 old.txt"
    )
    assert report.data() == {
        "exit_code": 0,
        "stdout": "读到 12 行\n",
        "stderr": "warning: slow\n",
        "stdout_truncated": False,
        "stderr_truncated": False,
        "changes": [
            {"path": "outputs/weekly.docx", "size": 12_600, "kind": "added"},
            {"path": "data.csv", "size": 10, "kind": "modified"},
            {"path": "old.txt", "size": 0, "kind": "deleted"},
        ],
        "changes_truncated": False,
    }


def test_empty_sections_are_left_out() -> None:
    report = script_report(ok_reply(exit_code=3, stdout=stream(" \n")), NO_SECRETS)

    assert report.text == "退出码：3"


def test_long_output_is_cut_and_says_so() -> None:
    """stdout 留开头，stderr 留末尾：异常的类型和说明在 traceback 的末尾。截在字中间的丢掉半个。"""
    stdout = "长" * STDOUT_MAX_BYTES
    stderr = "x" * STDERR_MAX_BYTES + "ValueError: 缺少标题"

    report = script_report(ok_reply(stdout=stream(stdout), stderr=stream(stderr)), NO_SECRETS)

    data = report.data()
    assert data["stdout"] == "长" * (STDOUT_MAX_BYTES // 3)
    assert data["stderr"].endswith("ValueError: 缺少标题")
    assert STDERR_MAX_BYTES - 3 < len(data["stderr"].encode()) <= STDERR_MAX_BYTES
    assert (data["stdout_truncated"], data["stderr_truncated"]) == (True, True)
    assert "标准输出（只留前 16 KiB）：\n" in report.text
    assert "标准错误（只留最后 4 KiB）：\n" in report.text


def test_output_the_executor_already_cut_is_marked_too() -> None:
    reply = ok_reply(stdout=stream("a", truncated=True), stderr=stream("b", truncated=True))

    report = script_report(reply, NO_SECRETS)

    assert "标准输出（只留前 16 KiB）：\na" in report.text
    assert "标准错误（太长，只留其中 4 KiB）：\nb" in report.text


def test_only_fifty_changes_are_listed() -> None:
    changes = [_change(f"outputs/{index:03}.txt") for index in range(53)]

    report = script_report(ok_reply(changes=changes), NO_SECRETS)

    lines = report.text.splitlines()
    assert lines[-2:] == ["新增 outputs/049.txt（1 B）", "另有 3 项"]
    data = report.data()
    assert (len(data["changes"]), data["changes_truncated"]) == (50, True)


def test_secrets_are_redacted_before_the_output_is_cut() -> None:
    """密钥跨过截断的位置时，也不会留下半个。"""
    before = "x" * (STDOUT_MAX_BYTES - 5)
    reply = ok_reply(
        stdout=stream(before + SECRET_VALUE + "y"),
        stderr=stream(SECRET_VALUE + "z" * (STDERR_MAX_BYTES - 5)),
        changes=[_change(f"outputs/{SECRET_VALUE}.txt")],
    )

    report = script_report(reply, REDACTOR)

    assert report.data()["changes"][0]["path"] == f"outputs/{MARKER}.txt"
    assert SECRET_VALUE[:5] not in report.text.replace(MARKER, "")
    assert SECRET_VALUE[-5:] not in report.text.replace(MARKER, "")


@pytest.mark.parametrize("name", ["stdout", "stderr"])
@pytest.mark.parametrize("before", [200, STDERR_MAX_BYTES * 2])
def test_half_a_secret_where_the_executor_cut_is_left_out(name: str, before: int) -> None:
    """executor 截断的位置正好在密钥中间：剩下的半个认不出来，末尾那一段就不交出去。"""
    output = stream("x" * before + "|" + SECRET_VALUE[:-4], truncated=True)

    report = script_report(ok_reply(**{name: output}), REDACTOR)

    data = report.data()
    assert data[name].strip("x") == ""
    assert data[f"{name}_truncated"] is True
    assert SECRET_VALUE[:5] not in report.text


def test_output_that_was_not_cut_keeps_its_last_character() -> None:
    reply = ok_reply(stdout=stream("读到 12 行"), stderr=stream("ValueError: 缺少标题"))

    data = script_report(reply, REDACTOR).data()

    assert (data["stdout"], data["stderr"]) == ("读到 12 行", "ValueError: 缺少标题")


def test_a_failed_run_has_an_exit_code_only_when_it_is_not_zero() -> None:
    """没跑完时 executor 也给 0，和真的退出码 0 分不开。"""
    unknown = script_report(failed_reply("MEMORY_LIMIT", stdout=stream("第一步")), NO_SECRETS)
    known = script_report(failed_reply("WORKSPACE_TOO_LARGE", exit_code=2), NO_SECRETS)

    assert (unknown.text, unknown.data()["exit_code"]) == ("标准输出：\n第一步", None)
    assert (known.text, known.data()["exit_code"]) == ("退出码：2", 2)
    assert ok_reply().status == EXECUTION_STATUS_SUCCEEDED


@pytest.mark.parametrize(
    ("size", "shown"),
    [(0, "0 B"), (1023, "1023 B"), (12_600, "12.3 KB"), (5 * KIB * KIB, "5.0 MB")],
)
def test_sizes_are_shown_in_the_nearest_unit(size: int, shown: str) -> None:
    assert shown_size(size) == shown
