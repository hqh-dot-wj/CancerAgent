"""代码检查（docs/design/store-v1.md 4.6 第 3 项）：没声明就起子进程的不通过，可疑的写法给警告。"""

from __future__ import annotations

import ast
import base64
import hashlib
import time
from pathlib import Path

import pytest

from app.checker import python_rules
from app.checker.checks import code
from app.checker.contracts import CheckerResult
from app.enums import CheckResult, FindingLevel
from tests.support.checks import rules_of, run_one
from tests.support.packages import function_manifest, function_package, skill_package

pytestmark = pytest.mark.unit

MAIN = "src/echo_tool/main.py"
# 现算的伪随机内容，长得像编码过的数据，不是任何真实的密钥
NOISE = b"".join(hashlib.sha256(bytes([number])).digest() for number in range(8))
CPU_SECONDS = 8


def check(source: str | bytes, **permissions: object) -> CheckerResult:
    manifest = function_manifest(permissions=permissions)
    return run_one(code.CHECKER, function_package(manifest, {MAIN: source}))


@pytest.mark.security
@pytest.mark.parametrize(
    "source",
    [
        'import subprocess\nsubprocess.run(["true"])\n',
        'import subprocess as sp\nsp.run(["true"])\n',
        'from subprocess import run\nrun(["true"])\n',
        'from os import system\nsystem("true")\n',
        'from os import system as go\ngo("true")\n',
        'from os import *\nsystem("true")\n',
        'import os\nrun = os.system\nrun("true")\n',
        'import os\nos.execvp("true", ["true"])\n',
        'import os\nos.spawnl(os.P_WAIT, "/bin/true", "true")\n',
        "import os\nos.fork()\n",
        'import os\nos.popen("true")\n',
        'import os\ngetattr(os, "system")("true")\n',
        '__import__("subprocess").run(["true"])\n',
        'from importlib import import_module\nimport_module("subprocess").run(["true"])\n',
        'import asyncio\nasyncio.run(asyncio.create_subprocess_exec("true"))\n',
        "from multiprocessing import Process\n",
        "from concurrent.futures import ProcessPoolExecutor\n",
        "import pty\n",
        "import ctypes.util\n",
        "import cffi\n",
        # 这个名字在文件里还指着别的
        'import os\n\n\ndef dump():\n    import json as os\n\n\nos.system("true")\n',
        'import os as json\n\n\ndef dump():\n    import json\n\n\njson.system("true")\n',
        'from json import dumps as run\nfrom os import system as run\nrun("true")\n',
        'import json as os\nimport os\nos.system("true")\n',
        # __import__ 给的是最外层的包
        '__import__("os.path").system("true")\n',
        # 事件循环上的，看不出对象是什么类型，按成员的名字认
        'import asyncio\nasyncio.get_running_loop().subprocess_exec(None, "true")\n',
        'def start(loop):\n    return loop.subprocess_shell(None, "true")\n',
        'def start(loop):\n    return getattr(loop, "subprocess_exec")(None, "true")\n',
    ],
)
def test_undeclared_subprocess_fails_however_it_is_written(source: str) -> None:
    """改名导入、从模块里导入、先赋值再调用、按名字导入、同一个名字导入两次，都查得到。"""
    result = check(source)
    assert result.result is CheckResult.FAILED
    assert "undeclared-subprocess" in rules_of(result)


def test_finding_points_at_the_first_line_and_counts_the_rest() -> None:
    result = check('import subprocess\n\n\ndef run() -> None:\n    subprocess.run(["true"])\n')
    [finding] = [item for item in result.findings if item.rule == "undeclared-subprocess"]
    assert (finding.file, finding.line, finding.level) == (MAIN, 1, FindingLevel.ERROR)
    assert finding.message == "清单没有声明 permissions.subprocess，却用了 subprocess，共 2 行"


@pytest.mark.parametrize(
    "lines",
    [
        # 一个名字导入上万次、用上万次
        [f"import module_{number} as x" for number in range(10_000)] + ["x.run()"] * 10_000,
        # 很长的一串属性：每一段都要算，但不能每一段都从头算
        [f"x{'.a' * 900}"] * 250,
    ],
    ids=["many-meanings", "long-chains"],
)
def test_cost_grows_with_the_file_not_faster(lines: list[str]) -> None:
    tree = ast.parse("\n".join([*lines, "import os as x", 'x.system("true")']))
    started = time.process_time()
    [hit] = python_rules.call_hits(tree, subprocess_declared=False)
    assert time.process_time() - started < CPU_SECONDS
    assert hit.message == "清单没有声明 permissions.subprocess，却用了 os.system"


def test_declared_subprocess_is_not_a_failure() -> None:
    result = check('import subprocess\nsubprocess.run(["true"])\n', subprocess=True)
    assert result.result is CheckResult.PASSED


@pytest.mark.parametrize(
    "source",
    [
        # 包里自己的模块，不是标准库的 os
        "from .os import system\nsystem()\n",
        "import os\nos.getcwd()\nos.environ.get('KEY')\n",
        "import re\nre.compile('x')\n",
        "from json import *\nsystem('x')\n",
        "class Runner:\n    def system(self) -> None: ...\n\n\nRunner().system()\n",
        "class Runner:\n    def subprocess_exec(self) -> None: ...\n",
        'PRICE = "每件 12.50 元"\nNAME = "report.docx"\nMODULE = "echo_tool.main"\n',
    ],
)
def test_ordinary_code_passes(source: str) -> None:
    result = check(source)
    assert result.result is CheckResult.PASSED
    assert result.findings == []


@pytest.mark.parametrize(
    ("source", "rule"),
    [
        ("eval('1')\n", "dynamic-code"),
        ("import builtins\nbuiltins.exec('1')\n", "dynamic-code"),
        ("compile('1', 'x', 'eval')\n", "dynamic-code"),
        # 导入之前、别的函数里的 compile 还是内置的那个，分不清就都提醒
        ("from re import compile\ncompile('x')\n", "dynamic-code"),
        ("import importlib\nimportlib.import_module(input())\n", "dynamic-import"),
        ("from importlib.util import spec_from_file_location\n", "dynamic-import"),
        ("import socket\nsocket.create_connection(('a', 1))\n", "raw-socket"),
        ("from pathlib import Path\nPath.home()\n", "home-directory"),
        ("from os import *\npath.expanduser('x')\n", "home-directory"),
        ('open("/etc/hostname")\n', "sensitive-path"),
        ('open("/proc/self/status")\n', "sensitive-path"),
        ('PATH = "~/notes.txt"\n', "sensitive-path"),
        (f'DATA = "{base64.b64encode(NOISE).decode()}"\n', "encoded-literal"),
        (f'DATA = b"{base64.b64encode(NOISE).decode()}"\n', "encoded-literal"),
        (f'DATA = "{NOISE.hex()}"\n', "encoded-literal"),
        (f"DATA = {NOISE!r}\n", "encoded-literal"),
        (f'KEY = "id={base64.b64encode(NOISE[:36]).decode()}"\n', "encoded-literal"),
    ],
)
def test_suspicious_code_is_a_warning(source: str, rule: str) -> None:
    result = check(source)
    assert result.result is CheckResult.WARNING
    assert rule in rules_of(result)


@pytest.mark.parametrize(
    ("literal", "shown"),
    [
        ("/etc/hostname", "/etc/hostname"),
        ("file:///etc/ssl/openssl.cnf", "file:///etc/ssl/openssl.cnf"),
        ("~/.config/周报/a.toml", "~/.config/周报/a.toml"),
        ("/home/%s/notes.txt", "/home/…"),
        ("/etc/demo.conf?key=demo-value", "/etc/demo.conf…"),
        ("~/demo-value demo-value", "~/demo-value…"),
        # 很长的一段可能是令牌
        (f"/proc/self/{'demo' * 10}/x", "/proc/self/…"),
        ("/etc" + "/a" * 30, "/etc" + "/a" * 5 + "…"),
    ],
)
def test_sensitive_path_shows_only_the_path(literal: str, shown: str) -> None:
    result = check(f'open("{literal}")\n')
    [finding] = [item for item in result.findings if item.rule == "sensitive-path"]
    assert finding.message == f"读写敏感位置：{shown}"


def test_paths_that_look_the_same_are_merged_with_a_count() -> None:
    """省略以后一样的合成一条，写上一共几行，后面的才不会看漏。"""
    lines = ['open("/etc/hostname")', 'open("/home/%s/a")', 'open("/home/%s/b")']
    found = [(item.message, item.line) for item in check("\n".join(lines)).findings]
    assert found == [("读写敏感位置：/etc/hostname", 1), ("读写敏感位置：/home/…，共 2 行", 2)]


def domains(result: CheckerResult) -> list[str]:
    found = [item for item in result.findings if item.rule == "undeclared-domain"]
    return [item.message.partition(" ")[0] for item in found]


def test_each_undeclared_domain_is_listed_once() -> None:
    """网址、单独的主机名、f 字符串、字节串里的都算；声明过的和本机地址不算。"""
    source = """
API = "https://api.example.test/v1"
AGAIN = "https://api.example.test/v2"
HOST = "files.example.com"
OTHER = b"wss://user@Push.Example.TEST:443/x"
ADDRESS = "http://203.0.113.9/"
LOCAL = "http://127.0.0.1:8000/", "http://localhost/"
DECLARED = "https://open.example.test/", "https://a.cdn.example.test/"


def url(name):
    return f"https://img.example.test/{name}"
"""
    result = check(source, network=["open.example.test", "*.cdn.example.test"])
    assert result.result is CheckResult.WARNING
    assert domains(result) == [
        "api.example.test",
        "files.example.com",
        "push.example.test",
        "203.0.113.9",
        "img.example.test",
    ]


def test_wildcard_covers_one_level_only() -> None:
    source = 'A = "https://a.b.cdn.example.test/"\nB = "https://cdn.example.test/"\n'
    result = check(source, network=["*.cdn.example.test"])
    assert domains(result) == ["a.b.cdn.example.test", "cdn.example.test"]


@pytest.mark.security
@pytest.mark.parametrize(
    ("source", "rule"),
    [
        ("def run(:\n", "python-syntax"),
        # 嵌套太深，解析器不认
        ("x = " + "(" * 300 + ")" * 300 + "\n", "python-syntax"),
        # 换一种编码解释，执行的内容就和看到的不同
        ("# -*- coding: utf-7 -*-\nx = 1\n", "source-encoding"),
        ("# coding: no-such-codec\n", "python-syntax"),
        ("\n".join(f"x{number} = {number}" for number in range(50_000)), "source-too-large"),
    ],
)
def test_code_that_cannot_be_checked_fails(source: str, rule: str) -> None:
    result = check(source)
    assert result.result is CheckResult.FAILED
    assert rules_of(result) == {rule}


def test_bandit_reports_medium_and_high_only() -> None:
    """assert 是低级别，不列；关掉证书校验是高级别。"""
    source = 'import httpx\nassert httpx\nhttpx.get("https://open.example.test", verify=False)\n'
    result = check(source, network=["open.example.test"])
    assert result.result is CheckResult.WARNING
    assert "bandit.B501" in rules_of(result)
    assert "bandit.B101" not in rules_of(result)
    assert result.checker_version.startswith("1 (bandit ")


def test_bandit_message_does_not_quote_arguments() -> None:
    """它的说明大多是固定的话，改权限的这一条会带上参数。"""
    [finding] = check('import os\nos.chmod("demo-value", 0o777)\n').findings
    assert finding.rule == "bandit.B103"
    assert finding.message == "Bandit：Chmod setting a permissive mask 0o777."


@pytest.mark.security
def test_nosec_comment_does_not_switch_bandit_off() -> None:
    result = check("import yaml\nyaml.load('x', yaml.Loader)  # nosec\n")
    assert rules_of(result) == {"bandit.B506"}


def test_bandit_does_not_repeat_our_own_rules() -> None:
    result = check("exec('1')\neval('1')\n")
    assert rules_of(result) == {"dynamic-code"}


@pytest.mark.security
def test_code_is_never_executed(tmp_path: Path) -> None:
    """文件开头就会写一个标记；检查完标记不在，说明只解析、没有执行。"""
    marker = tmp_path / "executed"
    result = check(f"open({str(marker)!r}, 'w').close()\n")
    # Linux 上临时目录在 /tmp 下，Bandit 会提醒一句
    assert result.result in {CheckResult.PASSED, CheckResult.WARNING}
    assert not marker.exists()


def test_every_python_file_in_a_skill_is_checked() -> None:
    """清单里没列出的脚本也能被导入，一样要查。"""
    path = "skills/weekly-report/scripts/helpers/tool.py"
    result = run_one(code.CHECKER, skill_package(extra={path: "import subprocess\n"}))
    assert result.result is CheckResult.FAILED
    assert result.findings[0].file == path


@pytest.mark.parametrize("package", [function_package(), skill_package()])
def test_sample_packages_pass(package: bytes) -> None:
    result = run_one(code.CHECKER, package)
    assert (result.result, result.findings) == (CheckResult.PASSED, [])
