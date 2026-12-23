"""函数包、技能脚本经过 executor 在真 Docker 上跑（store-v1.md 8.1–8.3、14.2、14.3），runc 也行。

要用真的运行镜像（images/python313）：tests/sandbox_image 的假运行器不认识包。
探测都是最小、无害的写法，只看我们自己的检查和隔离有没有生效；坏的包在测试里现造。
脚本出网的那一项在 test_sandbox_egress_proxy.py。默认不跑：-m sandbox。
"""

from __future__ import annotations

import errno
import json
import logging
import zipfile
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from app.config import ExecutorSettings
from app.generated.executor.v1 import executor_pb2
from app.redact import MARKER
from app.runtimes import RUNTIME_FILE, parse_manifest
from app.sandbox.docker import DockerDriver
from app.sandbox.driver import AttachedStream, DriverError
from app.service import ExecutorService
from images.export_runtime import export
from tests.package_support import (
    SKILL,
    build_snapshot,
    build_zip,
    function_fields,
    function_package,
    noise,
    read_snapshot,
    script_fields,
    skill_package,
)
from tests.redaction_support import SECRET
from tests.sandbox_support import (
    OUR_CONTAINERS,
    cleanup_driver,
    execute,
    our_container_ids,
    running_service,
)

pytestmark = pytest.mark.sandbox

SUCCEEDED = executor_pb2.EXECUTION_STATUS_SUCCEEDED
FAILED = executor_pb2.EXECUTION_STATUS_FAILED
MIB = 1024 * 1024
WORKSPACE_MB = ExecutorSettings(_env_file=None).workspace_mb  # 默认的大小
PACKAGE_MB = 40
LIMITS = executor_pb2.ExecutionLimits(timeout_ms=30_000, memory_mb=256)
DOCUMENT_LIBRARIES = {
    *("python-docx", "python-pptx", "openpyxl", "xlsxwriter", "pypdf", "pillow", "lxml"),
    *("beautifulsoup4", "jinja2", "markdown-it-py", "charset-normalizer"),
}

COUNT_WORDS = {
    "demo/main.py": """\
from demo import words


def run(text: str, *, ctx) -> dict:
    print("counting")
    return {
        "count": words.count(text),
        "unit": ctx.config["unit"],
        "secret_ok": len(ctx.secret("api_key")) == 20,
    }
""",
    "demo/words.py": "def count(text):\n    return len(text.split())\n",
}
# 第一次写下笔记，再改包里的文件；第二次看得到笔记，包还是原样
NOTES = """\
import os
from pathlib import Path

import helper

skill = Path(os.environ["AGENTPKG_SKILL_DIR"])
notes = Path("notes.txt")
print(notes.read_text() if notes.exists() else "还没有笔记")
print((skill / "reference.md").read_text(), helper.NAME)
notes.write_text("第一次写的")
(skill / "reference.md").write_text("改过")
(skill / "scripts" / "helper.py").write_text("NAME = '改过'")
"""
EXEC_PROBE = """\
import os, sys

try:
    os.execv("/bin/true", ["true"])
except OSError as exc:
    print(exc.errno)
    sys.exit(3)
"""
MOUNT_PROBE = """\
import json, os, stat

found = {}
for path in ("/pkg", "/workspace"):
    info, flags = os.stat(path), os.statvfs(path)
    found[path] = {
        "mb": flags.f_blocks * flags.f_frsize // (1024 * 1024),
        "noexec": bool(flags.f_flag & os.ST_NOEXEC),
        "nosuid": bool(flags.f_flag & os.ST_NOSUID),
        "nodev": bool(flags.f_flag & os.ST_NODEV),
        "owner": info.st_uid,
        "mode": stat.S_IMODE(info.st_mode),
    }
print(json.dumps(found))
"""
# 合计都正好在 64 MiB 的上限以内：一个写满；另一个是很多大小不齐的，按页记账时占的比合计多
FILLED = {
    "one-file": f"open('0.bin', 'wb').write(bytes({64 * MIB}))\n",
    "odd-sizes": (
        "for index in range(1000):\n"
        "    with open(f'{index}.bin', 'wb') as stream:\n        stream.truncate(67_108)\n"
    ),
}
ENVIRONMENT = """\
import os, sys

print(os.environ["PLATFORM"], os.environ["RETRIES"], os.environ["API_KEY"])
print("key:", os.environ["API_KEY"], file=sys.stderr)
print(len(os.environ["API_KEY"]))
"""


class RecordingDriver(DockerDriver):
    """记下创建沙箱容器的参数，以及每次执行用的是哪个容器。"""

    def __init__(self) -> None:
        super().__init__()
        self.configs: list[Mapping[str, Any]] = []
        self.used: list[str] = []

    async def create(self, config: Mapping[str, Any]) -> str:
        self.configs.append(config)
        return await super().create(config)

    @asynccontextmanager
    async def attach(self, container_id: str) -> AsyncIterator[AttachedStream]:
        self.used.append(container_id)
        async with super().attach(container_id) as stream:
            yield stream


@pytest.fixture
async def driver() -> RecordingDriver:
    """要在事件循环里构造（aiohttp 的会话要求）。"""
    return RecordingDriver()


@pytest.fixture
async def service(runtime_image: str, driver: RecordingDriver) -> AsyncIterator[ExecutorService]:
    async with (
        cleanup_driver(),
        running_service(runtime_image, driver=driver, workspace_mb=WORKSPACE_MB) as item,
    ):
        yield item


async def _script(
    service: ExecutorService, source: str, *, files: Mapping[str, str] | None = None, **fields: Any
) -> executor_pb2.ExecuteResponse:
    """把一段源码包成技能包里的 scripts/run.py 跑一次；files 是技能目录里另外的文件。"""
    extra = {f"skills/{SKILL}/{path}": text for path, text in (files or {}).items()}
    scripts = {f"skills/{SKILL}/scripts/run.py": source, **extra}
    return await execute(service, **script_fields(build_zip(scripts), limits=LIMITS, **fields))


# ---------------------------------------------------------------- 函数包


async def test_function_package_entry_is_called(service: ExecutorService) -> None:
    response = await execute(
        service,
        **function_fields(function_package(COUNT_WORDS), "demo.main:run"),
        arguments_json=json.dumps({"text": "a b c"}).encode(),
        config_json=b'{"unit": "words"}',
        secrets={"API_KEY": "x" * 20},
    )
    assert response.status == SUCCEEDED, response
    assert json.loads(response.output_json) == {"count": 3, "unit": "words", "secret_ok": True}
    assert response.stdout.text == "counting\n"
    assert (response.workspace, len(response.changes)) == (b"", 0)


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"src/demo/main.py": "x = 1\n", "../escape.txt": "x"}, "'../escape.txt'"),
        ({"src/demo/main.py": "x = 1\n", "/pkg/escape.txt": "x"}, "'/pkg/escape.txt'"),
        ({"src/demo/main.py": "x = 1\n", "src/zeros.bin": bytes(4 * MIB)}, "压缩比"),
    ],
)
async def test_packages_that_break_the_rules_are_refused(
    service: ExecutorService, files: dict[str, str | bytes], reason: str
) -> None:
    response = await execute(service, **function_fields(build_zip(files), "demo.main:run"))
    assert (response.status, response.error_code) == (FAILED, "PACKAGE_INVALID")
    assert reason in response.error_message


async def test_script_package_must_hold_one_skill(service: ExecutorService) -> None:
    package = build_zip({"skills/a/scripts/run.py": "", "skills/b/scripts/run.py": ""})
    response = await execute(service, **script_fields(package))
    assert (response.status, response.error_code) == (FAILED, "PACKAGE_INVALID")


# ---------------------------------------------------------------- 工作区


async def test_files_are_kept_between_runs_but_package_changes_are_not(
    service: ExecutorService, driver: RecordingDriver
) -> None:
    files = {"reference.md": "原样", "scripts/helper.py": "NAME = '原样'"}
    first = await _script(service, NOTES, files=files)
    assert (first.status, first.exit_code) == (SUCCEEDED, 0), first
    assert first.stdout.text == "还没有笔记\n原样 原样\n"
    size = len("第一次写的".encode())
    assert [(c.path, c.size, c.kind) for c in first.changes] == [("notes.txt", size, "added")]
    assert read_snapshot(first.workspace) == {"notes.txt": "第一次写的".encode()}

    second = await _script(service, NOTES, files=files, workspace=first.workspace)
    assert (second.status, second.exit_code) == (SUCCEEDED, 0), second
    assert second.stdout.text == "第一次写的\n原样 原样\n"
    assert (second.workspace, len(second.changes)) == (b"", 0)  # 写的内容和原来一样

    assert len(set(driver.used)) == 2  # 两次执行，两个容器


async def test_workspace_over_the_limit(service: ExecutorService) -> None:
    source = "print('ran')\nfor i in range(1001):\n    open(f'{i}.txt', 'w').close()\n"
    response = await _script(service, source, workspace=build_snapshot({"keep.txt": "k"}))
    assert (response.status, response.error_code) == (FAILED, "WORKSPACE_TOO_LARGE")
    assert response.stdout.text == "ran\n"
    assert (response.workspace, len(response.changes)) == (b"", 0)


@pytest.mark.parametrize("source", FILLED.values(), ids=FILLED.keys())
async def test_a_full_workspace_does_not_block_the_next_script(
    service: ExecutorService, source: str
) -> None:
    """写到上限以后，下一个脚本照样起得来，删得掉文件。"""
    first = await _script(service, source)
    assert (first.status, first.exit_code) == (SUCCEEDED, 0), first.error_message
    remove = "import os\nos.remove('0.bin')\nprint('removed')\n"
    second = await _script(service, remove, workspace=first.workspace)
    assert (second.status, second.exit_code) == (SUCCEEDED, 0), second.error_message
    assert second.stdout.text == "removed\n"
    assert [(item.path, item.kind) for item in second.changes] == [("0.bin", "deleted")]


async def test_largest_blocks_go_both_ways(service: ExecutorService) -> None:
    """接近上限的包和工作区一起送进去，改过的工作区整个送回来。"""
    big = noise(15 * MIB, b"workspace")
    files: dict[str, str | bytes] = {
        f"skills/{SKILL}/scripts/run.py": "open('small.txt', 'w').write('x')\n",
        f"skills/{SKILL}/assets/data.bin": noise(7 * MIB, b"package"),
    }
    package = build_zip(files, method=zipfile.ZIP_STORED)
    workspace = build_snapshot({"big.bin": big})
    response = await execute(service, **script_fields(package, workspace=workspace, limits=LIMITS))
    assert (response.status, response.exit_code) == (SUCCEEDED, 0), response.error_message
    assert [c.path for c in response.changes] == ["small.txt"]
    assert read_snapshot(response.workspace) == {"big.bin": big, "small.txt": b"x"}


# ---------------------------------------------------------------- 隔离和环境


async def test_starting_programs_is_denied_and_can_be_caught(service: ExecutorService) -> None:
    response = await _script(service, EXEC_PROBE)
    assert response.status == SUCCEEDED, response
    assert (response.stdout.text, response.exit_code) == (f"{errno.EPERM}\n", 3)


async def test_package_mount_has_the_same_options_as_the_workspace(
    service: ExecutorService,
) -> None:
    response = await _script(service, MOUNT_PROBE)
    shared = {"noexec": True, "nosuid": True, "nodev": True, "owner": 65534, "mode": 0o700}
    assert json.loads(response.stdout.text) == {
        "/pkg": {"mb": PACKAGE_MB, **shared},
        "/workspace": {"mb": WORKSPACE_MB, **shared},
    }


async def test_config_and_secrets_reach_the_environment_only(
    service: ExecutorService, driver: RecordingDriver, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    response = await _script(
        service,
        ENVIRONMENT,
        config_json=json.dumps({"platform": "demo", "retries": 3}).encode(),
        secrets={"API_KEY": SECRET},
    )
    assert response.exit_code == 0, response
    assert response.stdout.text == f"demo 3 {MARKER}\n{len(SECRET)}\n"
    assert response.stderr.text == f"key: {MARKER}\n"
    assert SECRET.encode() not in response.SerializeToString()
    assert SECRET not in caplog.text
    assert SECRET not in repr(driver.configs)


# ---------------------------------------------------------------- 运行环境清单


async def test_manifest_matches_the_image(service: ExecutorService) -> None:
    """清单里的版本，和脚本在沙箱里看到的一致。"""
    runtime = service.runtime
    assert runtime is not None
    listed = {item.name: item.version for item in runtime.distributions}
    assert listed.keys() >= DOCUMENT_LIBRARIES
    assert not listed.keys() & {"pip", "setuptools", "wheel"}
    source = (
        "import importlib.metadata as m, json, platform, sys\n"
        "found = {name: m.version(name) for name in sys.argv[1:]}\n"
        "print(json.dumps([platform.python_version(), found]))\n"
    )
    response = await _script(service, source, args=sorted(listed), runtime=runtime.name)
    assert json.loads(response.stdout.text) == [runtime.python_version, listed]


async def test_reading_an_image_file_leaves_no_container(runtime_image: str) -> None:
    async with cleanup_driver() as driver:
        before = await our_container_ids(driver)
        raw = await driver.read_image_file(runtime_image, RUNTIME_FILE, OUR_CONTAINERS)
        assert parse_manifest(raw).name == "python-3.13"
        with pytest.raises(DriverError):
            await driver.read_image_file(runtime_image, "/opt/missing.json", OUR_CONTAINERS)
        assert await our_container_ids(driver) == before


def test_export_writes_the_same_bytes(runtime_image: str, tmp_path: Path) -> None:
    """仓库用的那份清单从镜像里原样导出（images/export_runtime.py）。"""
    target = tmp_path / "runtime.json"
    runtime = export(runtime_image, target)
    assert parse_manifest(target.read_bytes()) == runtime
    assert b"\r" not in target.read_bytes()


async def test_warm_containers_hold_nothing(
    service: ExecutorService, driver: RecordingDriver
) -> None:
    """池里的容器先于请求建好：创建参数里没有包、工作区、参数的任何内容。"""
    pools = service.pools
    assert pools is not None
    await pools.settle()
    warm = {item.id for item in pools.live()}
    assert warm
    package = skill_package({"run.py": "print('hi')\n"})
    response = await execute(service, **script_fields(package, args=["ARG-MARK"], limits=LIMITS))
    assert response.stdout.text == "hi\n"
    assert driver.used[0] in warm
    assert "ARG-MARK" not in repr(driver.configs)
