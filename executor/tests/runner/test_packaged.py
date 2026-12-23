"""带包的执行（store-v1.md 8.2）：解包后找入口、调函数、跑脚本、traceback 只留包里的帧。

在测试进程里直接调子进程用的那几个函数，不起子进程；真的子进程在 test_packaged_linux.py。
测试包里的顶层模块不叫 app：测试进程已经导入了 executor 自己的 app。
"""

from __future__ import annotations

import errno
import hashlib
import json
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from runner import packaged, runner, script, usercode
from runner.bundle import BundleError
from runner.channel import ChildJob
from runner.packaged import Blocks, Places, Program
from runner.protocol import (
    CODE_ERROR,
    ERROR_MESSAGE_MAX_CHARS,
    PACKAGE_INVALID,
    RESOURCE_LIMIT,
    RunnerKind,
    RunnerRequest,
)
from runner.redact import MARKER
from runner.request import parse_request
from runner.runner import execute_packaged
from runner.snapshot import FileState
from tests.package_support import (
    SKILL,
    Content,
    build_snapshot,
    build_zip,
    function_package,
    skill_package,
)
from tests.redaction_support import SECRET
from tests.runner.helpers import make_request

pytestmark = pytest.mark.usefixtures("clean_imports")

KEYS = {"v", "status", "output", "error", "stdout", "stderr", "analysis"}
SCRIPT_KEYS = KEYS | {"exit_code", "changes", "blocks"}
WHO_AM_I = "import html\n\n\ndef run():\n    return {'who': html.WHO}\n"


@pytest.fixture
def clean_imports(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """用户代码改的导入状态测完还原：模块表、sys.path、sys.argv。"""
    modules = dict(sys.modules)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    yield
    sys.modules.clear()
    sys.modules.update(modules)


@pytest.fixture
def places(tmp_path: Path) -> Places:
    workspace, package = tmp_path / "workspace", tmp_path / "pkg"
    workspace.mkdir()
    package.mkdir()
    return Places(workspace=str(workspace), package=str(package))


def _request(package: bytes, workspace: bytes = b"", **fields: Any) -> RunnerRequest:
    blocks = {"package": len(package), "workspace": len(workspace)}
    return parse_request(json.dumps({**make_request(""), "blocks": blocks, **fields}).encode())


def _script_request(package: bytes, workspace: bytes = b"", **fields: Any) -> RunnerRequest:
    base = {"kind": "script", "entry": "", "script": "scripts/run.py"}
    return _request(package, workspace, **{**base, **fields})


def _job(
    program: Program,
    places: Places,
    *,
    kind: RunnerKind = "function",
    entry: str = "",
    arguments: dict[str, object] | None = None,
    config: dict[str, object] | None = None,
    redact: list[str] | None = None,
    args: list[str] | None = None,
) -> ChildJob:
    return {
        "kind": kind,
        "entry": entry,
        "source_path": program.script_path,
        "arguments": arguments or {},
        "config": config or {},
        "idempotency_key": "req-1",
        "timeout_ms": 1000,
        "memory_mb": 256,
        "output_bytes": 4096,
        "fsize_bytes": 1024,
        "redact": redact or [],
        "package_dir": places.package,
        "import_dir": program.import_dir,
        "args": args or [],
    }


def _call(
    places: Places, sources: Mapping[str, Content], entry: str = "demo.main:run", **job: Any
) -> dict[str, Any]:
    """解开函数包，调入口，返回结果通道上的消息。job 是 _job 的关键字参数。"""
    package = function_package(sources)
    request = _request(package, kind="function", entry=entry)
    program = packaged.open_program(request, Blocks(package), places)
    message = json.loads(usercode.run_job(_job(program, places, entry=entry, **job)))
    assert isinstance(message, dict)
    return message


# ---------------------------------------------------------------- 函数包


def test_entry_is_imported_from_src(places: Places) -> None:
    sources = {
        "demo/__init__.py": "",
        "demo/main.py": "from demo.words import count\n\n\ndef run(x):\n    return count(x)\n",
        "demo/words.py": 'def count(text):\n    return {"count": len(text.split())}\n',
    }
    message = _call(places, sources, arguments={"x": "a b c"})
    assert message == {"status": "succeeded", "output": {"count": 3}}
    assert sys.path[0] == str(Path(places.package, "src"))


def test_packages_do_not_need_init_files(places: Places) -> None:
    message = _call(places, {"demo/main.py": "def run():\n    return {}\n"})
    assert message["status"] == "succeeded"


def test_ctx_works_the_same_way(places: Places) -> None:
    source = 'def run(*, ctx):\n    return {**ctx.config, "key": ctx.idempotency_key}\n'
    message = _call(places, {"tool.py": source}, "tool:run", config={"unit": "c"})
    assert message["output"] == {"unit": "c", "key": "req-1"}


def test_package_module_may_be_called_runner(places: Places) -> None:
    """包里叫 runner 的模块是包自己的，不是运行器的。"""
    sources = {
        "runner/__init__.py": "",
        "runner/protocol.py": "WHO = 'package'\n",
        "runner/main.py": (
            "from runner import protocol\n\n\ndef run():\n    return {'who': protocol.WHO}\n"
        ),
    }
    assert _call(places, sources, "runner.main:run")["output"] == {"who": "package"}


@pytest.mark.parametrize(
    ("sources", "entry"),
    [
        ({"token.py": "def run():\n    return {'who': 'package'}\n"}, "token:run"),
        ({"html/__init__.py": "WHO = 'package'\n", "html/main.py": WHO_AM_I}, "html.main:run"),
    ],
    ids=["file", "directory"],
)
def test_package_modules_win_over_the_ones_already_loaded(
    places: Places, sources: dict[str, Content], entry: str
) -> None:
    """运行器自己也用标准库，这些模块已经载入了：包里有同名的，导入到的要是包里的。"""
    assert entry.partition(":")[0].partition(".")[0] in sys.modules
    assert _call(places, sources, entry)["output"] == {"who": "package"}


def test_a_plain_directory_does_not_hide_the_standard_library(places: Places) -> None:
    """没有 __init__.py 的同名目录只是命名空间包，直接跑 python 时找到的也是标准库的那个。"""
    source = "import html\n\n\ndef run():\n    return {'text': html.escape('<')}\n"
    sources = {"html/page.txt": "x", "demo/main.py": source}
    assert _call(places, sources)["output"] == {"text": "&lt;"}


@pytest.mark.parametrize(
    ("sources", "entry", "kind"),
    [
        ({"demo/main.py": "x = 1\n"}, "demo.main:run", "AttributeError"),
        ({"demo/main.py": "run = 1\n"}, "demo.main:run", "TypeError"),
        ({"demo/other.py": ""}, "demo.main:run", "ModuleNotFoundError"),
        ({"demo/main.py": "import nowhere_to_be_found\n"}, "demo.main:run", "ModuleNotFoundError"),
    ],
)
def test_entry_that_cannot_be_called(
    places: Places, sources: dict[str, Content], entry: str, kind: str
) -> None:
    message = _call(places, sources, entry)
    assert message["status"] == "failed"
    assert (message["error"]["code"], message["error"]["type"]) == (CODE_ERROR, kind)
    assert places.package not in json.dumps(message, ensure_ascii=False)


def test_traceback_keeps_only_package_frames(places: Places) -> None:
    """中间隔着标准库的帧（json 的回调）：只留包里的，路径是包内路径。"""
    sources = {
        "demo/main.py": (
            "import json\n\nfrom demo import hook\n\n\n"
            "def run():\n    return json.loads('{\"a\": 1}', object_hook=hook.fail)\n"
        ),
        "demo/hook.py": "def fail(value):\n    raise ValueError('bad value')\n",
    }
    text = _call(places, sources)["error"]["traceback"]
    assert 'File "src/demo/main.py", line 7, in run' in text
    assert 'File "src/demo/hook.py", line 2, in fail' in text
    assert "raise ValueError('bad value')" in text
    assert text.count("File ") == 2
    assert text.endswith("ValueError: bad value\n")
    assert places.package not in text


def test_syntax_error_shows_the_path_inside_the_package(places: Places) -> None:
    text = _call(places, {"demo/main.py": "def run(:\n    pass\n"})["error"]["traceback"]
    assert 'File "src/demo/main.py", line 1' in text
    assert "SyntaxError" in text
    assert places.package not in text


def test_chained_errors_are_filtered_too(places: Places) -> None:
    source = (
        "import json\n\n\ndef run():\n    try:\n        json.loads('nope')\n"
        "    except ValueError as exc:\n        raise RuntimeError('wrapped') from exc\n"
    )
    text = _call(places, {"demo/main.py": source})["error"]["traceback"]
    assert text.count('File "src/demo/main.py"') == 2
    assert "JSONDecodeError" in text
    assert "decoder.py" not in text


def test_secrets_are_redacted_in_package_errors(places: Places) -> None:
    source = f"def run():\n    raise ValueError('key {SECRET}')\n"
    message = _call(places, {"demo/main.py": source}, redact=[SECRET])
    assert SECRET not in json.dumps(message)
    assert MARKER in message["error"]["message"]
    assert MARKER in message["error"]["traceback"]


# ---------------------------------------------------------------- 脚本


def _run_script(places: Places, scripts: Mapping[str, Content], **job: Any) -> int:
    """解开技能包，在测试进程里跑 scripts/run.py，返回退出码。"""
    package = skill_package(scripts)
    program = packaged.open_program(_script_request(package), Blocks(package), places)
    try:
        script.run(_job(program, places, kind="script", **job))
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else int(exc.code is not None)
    return 0


def test_script_runs_as_main_with_its_arguments(
    places: Places, capsys: pytest.CaptureFixture[str]
) -> None:
    source = (
        "import json, sys\n\nimport helper\n\nif __name__ == '__main__':\n"
        "    print(json.dumps([sys.argv, __file__, helper.WHO]))\n"
    )
    scripts = {"run.py": source, "helper.py": "WHO = 'neighbour'\n"}
    assert _run_script(places, scripts, args=["--name", "报告 一"]) == 0
    path = str(Path(places.package, "skills", SKILL, "scripts", "run.py"))
    assert json.loads(capsys.readouterr().out) == [[path, "--name", "报告 一"], path, "neighbour"]


def test_scripts_import_their_neighbours_first(
    places: Places, capsys: pytest.CaptureFixture[str]
) -> None:
    """脚本旁边有和标准库同名的文件，包括跑脚本时才会用到的 pkgutil。"""
    names = ["pkgutil", "token", "types"]
    source = "".join(f"import {name}\nprint({name}.WHO)\n" for name in names)
    scripts = {f"{name}.py": f"WHO = 'my {name}'\n" for name in names}
    assert _run_script(places, {"run.py": source, **scripts}) == 0
    assert capsys.readouterr().out == "my pkgutil\nmy token\nmy types\n"


def test_script_is_the_main_module(places: Places, capsys: pytest.CaptureFixture[str]) -> None:
    """和直接跑一样：__main__ 就是这个脚本，跑完以后（atexit、别的线程里）也还是。"""
    source = (
        "import sys\n\nmain = sys.modules['__main__']\nmain.found = 'here'\nprint(found)\n"
        "print(__name__, __package__, __spec__, main.__file__ == __file__)\n"
    )
    assert _run_script(places, {"run.py": source}) == 0
    assert capsys.readouterr().out == "here\n__main__ None None True\n"
    assert vars(sys.modules["__main__"])["found"] == "here"


def test_script_starts_with_the_same_names(
    places: Places, capsys: pytest.CaptureFixture[str]
) -> None:
    """和 Python 3.13 直接跑脚本时，__main__ 里一开始有的一样。"""
    source = (
        "found = sorted(globals())\nimport builtins, json\n"
        "print(json.dumps([found, __builtins__ is builtins, __cached__, __annotations__]))\n"
    )
    assert _run_script(places, {"run.py": source}) == 0
    names = [
        "annotations",
        "builtins",
        "cached",
        "doc",
        "file",
        "loader",
        "name",
        "package",
        "spec",
    ]
    found = json.loads(capsys.readouterr().out)
    assert found == [[f"__{name}__" for name in names], True, None, {}]


@pytest.mark.parametrize(
    ("source", "code"),
    [
        ("import sys\nsys.exit(3)\n", 3),
        ("import sys\nsys.exit()\n", 0),
        ("raise SystemExit('nope')\n", 1),
        ("1 / 0\n", 1),
        ("raise KeyboardInterrupt\n", 1),
    ],
)
def test_script_exit_codes(places: Places, source: str, code: int) -> None:
    assert _run_script(places, {"run.py": source}) == code


def test_script_traceback_goes_to_stderr(
    places: Places, capsys: pytest.CaptureFixture[str]
) -> None:
    scripts = {
        "run.py": "import helper\n\nhelper.fail()\n",
        "helper.py": f"def fail():\n    raise ValueError('{SECRET}')\n",
    }
    assert _run_script(places, scripts, redact=[SECRET]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f'File "skills/{SKILL}/scripts/run.py", line 3, in <module>' in captured.err
    assert f'File "skills/{SKILL}/scripts/helper.py", line 2, in fail' in captured.err
    assert "runpy" not in captured.err
    assert places.package not in captured.err
    assert f"ValueError: {MARKER}" in captured.err
    assert SECRET not in captured.err


def test_script_may_close_stderr(places: Places, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stderr", None)
    assert _run_script(places, {"run.py": "1 / 0\n"}) == 1


# ---------------------------------------------------------------- 解包之后


def test_script_program_environment(places: Places) -> None:
    package = skill_package({"tools/run.py": ""})
    request = _script_request(package, script="scripts/tools/run.py")
    program = packaged.open_program(request, Blocks(package), places)
    skill = Path(places.package, "skills", SKILL)
    assert Path(program.import_dir) == skill / "scripts" / "tools"
    assert Path(program.script_path) == skill / "scripts" / "tools" / "run.py"
    assert program.env == {
        "AGENTPKG_SKILL_DIR": str(skill),
        "AGENTPKG_WORKSPACE": places.workspace,
        "AGENTPKG_IDEMPOTENCY_KEY": "req-1",
    }


def test_blocks_are_released_after_unpacking(places: Places) -> None:
    """解开以后不再占着：接着要跑的是用户代码，内存要留给它。"""
    package = skill_package({"run.py": ""})
    data = build_snapshot({"a.txt": "a"})
    blocks = Blocks(package, data)
    program = packaged.open_program(_script_request(package, data), blocks, places)
    assert (blocks.package, blocks.workspace) == (b"", b"")
    state = FileState(size=1, sha256=hashlib.sha256(b"a").hexdigest())
    assert program.before.files == {"a.txt": state}
    assert "a.txt" not in repr(Blocks(package, data))


@pytest.mark.parametrize(
    "package",
    [
        skill_package({"other.py": ""}),
        skill_package({"run.py/inner.txt": ""}),
        function_package({"app.py": ""}),
        build_zip({"scripts/run.py": ""}),
    ],
    ids=["missing", "directory", "no-skill", "outside"],
)
def test_missing_script_is_an_invalid_package(places: Places, package: bytes) -> None:
    with pytest.raises(BundleError) as caught:
        packaged.open_program(_script_request(package), Blocks(package), places)
    assert caught.value.code == PACKAGE_INVALID


# ---------------------------------------------------------------- 不合规时不起子进程


def _refused(places: Places, request: RunnerRequest, blocks: Blocks) -> dict[str, Any]:
    """解释器给一个不存在的路径：要是起了子进程，这里就会失败。"""
    reply = execute_packaged(request, blocks, places, "no-such-python")
    assert reply.snapshot == b""
    assert reply.frame["status"] == "failed"
    assert reply.frame["stdout"] == {"text": "", "truncated": False, "total_bytes": 0}
    return dict(reply.frame)


def test_bad_function_package_becomes_a_failed_frame(places: Places) -> None:
    request = _request(b"xx", kind="function", entry="app:run")
    frame = _refused(places, request, Blocks(b"xx"))
    assert set(frame) == KEYS
    assert frame["error"]["code"] == PACKAGE_INVALID


def test_bad_script_package_and_workspace_become_failed_frames(places: Places) -> None:
    frame = _refused(places, _script_request(b"xx"), Blocks(b"xx"))
    assert set(frame) == SCRIPT_KEYS
    assert (frame["exit_code"], frame["changes"], frame["blocks"]) == (None, [], {"workspace": 0})
    package = skill_package({"run.py": ""})
    request = _script_request(package, b"xx")
    frame = _refused(places, request, Blocks(package, b"xx"))
    assert frame["error"]["code"] == PACKAGE_INVALID
    assert "工作区快照" in frame["error"]["message"]


def test_too_many_files_in_the_workspace(places: Places) -> None:
    """脚本还没跑：不能报成跑完以后工作区超限（store-v1.md 8.1）。"""
    package = skill_package({"run.py": ""})
    data = build_snapshot({f"f{index}": "" for index in range(1001)})
    frame = _refused(places, _script_request(package, data), Blocks(package, data))
    assert frame["error"]["code"] == PACKAGE_INVALID
    assert "文件超过 1000 个" in frame["error"]["message"]


@pytest.mark.parametrize(
    ("secret", "path"),
    [
        (SECRET, f"../{SECRET}"),
        (SECRET, "../" + "x" * 180 + SECRET),
        (SECRET, "../" + "x" * (ERROR_MESSAGE_MAX_CHARS - 40) + SECRET),
        ("mot-de-passe-très-secret", "a\n/mot-de-passe-très-secret"),
        ("it's-a-secret-value", '"a"\n/it\'s-a-secret-value'),
    ],
    ids=["short", "far-in", "at-the-cut", "not-ascii", "quotes"],
)
def test_names_in_error_messages_are_redacted(places: Places, secret: str, path: str) -> None:
    """不合规的路径会写进错误信息，里面可能带着密钥：不能先截短、改写，再去找密钥。"""
    package = build_zip({path: ""})
    request = _request(package, kind="function", entry="app:run", redact=[secret])
    message = _refused(places, request, Blocks(package))["error"]["message"]
    assert not any(secret[start : start + 6] in message for start in range(len(secret) - 5))
    assert MARKER in message


@pytest.fixture
def no_room(monkeypatch: pytest.MonkeyPatch) -> None:
    """任务写不下：起子进程之前就出错。"""

    def fail(*_args: object) -> int:
        raise OSError(errno.ENOSPC, "No space left on device", "/workspace/tmp/job")

    monkeypatch.setattr(runner, "_workspace_bytes", lambda _workspace: 1)  # 只在 Linux 上算得出
    monkeypatch.setattr(runner, "_job_fd", fail)


@pytest.mark.usefixtures("no_room")
def test_a_job_that_cannot_be_prepared_becomes_a_failed_frame(places: Places) -> None:
    """不能没有结果帧就退出：那样平台只能说脚本可能已经运行过。"""
    package = skill_package({"run.py": ""})
    frame = _refused(places, _script_request(package), Blocks(package))
    assert frame["error"]["code"] == RESOURCE_LIMIT
    assert frame["error"]["message"] == "执行没有准备好，代码没有运行：No space left on device"
    assert (frame["exit_code"], frame["changes"], frame["blocks"]) == (None, [], {"workspace": 0})


@pytest.mark.usefixtures("no_room")
def test_the_same_goes_for_runs_without_a_package(places: Places) -> None:
    request = parse_request(json.dumps(make_request("def main():\n    return {}\n")).encode())
    frame = runner.execute(request, places.workspace, "no-such-python")
    assert set(frame) == KEYS
    assert frame["error"] is not None
    assert frame["error"]["code"] == RESOURCE_LIMIT


def test_the_reason_comes_before_a_long_path(places: Places) -> None:
    """路径长到说明要截断时，剩下的那一段也要看得出为什么不行。"""
    package = build_zip({"x" * 5000: ""})
    request = _request(package, kind="function", entry="app:run")
    message = _refused(places, request, Blocks(package))["error"]["message"]
    assert len(message) == ERROR_MESSAGE_MAX_CHARS
    assert "有一段超过 100 字节" in message
