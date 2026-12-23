"""第二项，运行环境（docs/design/store-v1.md 4.6、8.3）。

清单的 runtime.requires 和脚本里 PEP 723 声明的依赖，都要在 STORE_RUNTIMES_FILE 列出的运行环境里，
版本也要满足；脚本的 requires-python 要包含运行环境的 Python 版本。

没有声明依赖时用不着这个文件；声明了而没有配，是我们自己没配好，算检查器出错。

说明里只写解析出来的名字和版本范围，不写原文：安装地址里可能有口令，写错的依赖里什么都可能有。
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from pydantic import BaseModel, ValidationError

from app.checker.base import CheckContext, Checker
from app.checker.contracts import Finding
from app.checker.findings import CheckerError, make_finding
from app.checker.script_metadata import ScriptMetadata, ScriptMetadataError, read_script_metadata
from app.enums import FindingLevel

_BASE_PREFIX = "python-"
_PATCHES = 100


class Distribution(BaseModel):
    name: str
    version: str


class RuntimeFile(BaseModel):
    """和运行镜像里的 /opt/agentplatform/runtime.json 相同（8.3）；name 是 PEP 503 的规范写法。"""

    name: str
    python_version: str
    distributions: list[Distribution]


@dataclass(frozen=True, slots=True)
class _Place:
    file: str
    line: int | None = None

    def error(self, rule: str, message: str) -> Finding:
        return make_finding(rule, FindingLevel.ERROR, message, file=self.file, line=self.line)


@dataclass(frozen=True, slots=True)
class _Declared:
    """包里声明的一条依赖。number 是同一处的第几条，从 1 数。"""

    text: str
    place: _Place
    number: int


def _declared(entries: Sequence[str], place: _Place) -> list[_Declared]:
    return [_Declared(text, place, number) for number, text in enumerate(entries, start=1)]


def _load(settings_path: str | None, base: str) -> RuntimeFile:
    if settings_path is None:
        raise CheckerError("没有配置运行环境清单（STORE_RUNTIMES_FILE），查不了依赖")
    try:
        found = RuntimeFile.model_validate_json(Path(settings_path).read_bytes())
    except (OSError, ValidationError):
        raise CheckerError("运行环境清单（STORE_RUNTIMES_FILE）读不出来") from None
    if found.name != base:
        raise CheckerError(f"运行环境清单是 {found.name} 的，包要的是 {base}")
    return found


def _marker_environment(python_version: str) -> dict[str, str]:
    """环境标记按沙箱算：Linux 上的 CPython。"""
    major, minor, *_ = python_version.split(".")
    return {
        "implementation_name": "cpython",
        "implementation_version": python_version,
        "os_name": "posix",
        "platform_machine": "x86_64",
        "platform_python_implementation": "CPython",
        "platform_release": "",
        "platform_system": "Linux",
        "platform_version": "",
        "python_full_version": python_version,
        "python_version": f"{major}.{minor}",
        "sys_platform": "linux",
        "extra": "",
    }


def _dependency_findings(declared: _Declared, runtime: RuntimeFile) -> Iterator[Finding]:
    place = declared.place
    try:
        wanted = Requirement(declared.text)
    except InvalidRequirement:
        message = f"第 {declared.number} 项依赖不是 PEP 508 的写法"
        yield place.error("dependency-invalid", message)
        return
    name = canonicalize_name(wanted.name)
    if wanted.url is not None:
        yield place.error("dependency-url", f"{name} 不能从地址安装，只能用运行环境里预装的库")
        return
    environment = _marker_environment(runtime.python_version)
    if wanted.marker is not None and not wanted.marker.evaluate(environment):
        return
    installed = {item.name: item.version for item in runtime.distributions}.get(name)
    if installed is None:
        yield place.error("dependency-missing", f"运行环境 {runtime.name} 里没有 {name}")
    elif not wanted.specifier.contains(installed, prereleases=True):
        asked = f"{name}{wanted.specifier}"
        message = f"运行环境 {runtime.name} 里的 {name} 是 {installed}，不满足「{asked}」"
        yield place.error("dependency-version", message)
    elif wanted.extras:
        extras = "、".join(sorted(wanted.extras))
        message = f"{name} 的附加依赖 {extras} 装没装齐，要人工核对"
        yield make_finding(
            "dependency-extra", FindingLevel.WARNING, message, file=place.file, line=place.line
        )


def _python_fits(specifier: SpecifierSet, ctx: CheckContext, base: str) -> bool:
    """没有运行环境清单时只知道大版本，有一个修订版在范围里就算包含。"""
    if ctx.settings.runtimes_file is not None:
        versions = [_load(ctx.settings.runtimes_file, base).python_version]
    else:
        major_minor = base.removeprefix(_BASE_PREFIX)
        versions = [f"{major_minor}.{patch}" for patch in range(_PATCHES)]
    return any(specifier.contains(version, prereleases=True) for version in versions)


def _python_findings(
    metadata: ScriptMetadata, place: _Place, ctx: CheckContext, base: str
) -> Iterator[Finding]:
    wanted = metadata.requires_python
    if wanted is None:
        return
    try:
        specifier = SpecifierSet(wanted)
    except InvalidSpecifier:
        yield place.error("requires-python", "requires-python 不是 PEP 440 的写法")
        return
    if not _python_fits(specifier, ctx, base):
        yield place.error("requires-python", f"requires-python「{specifier}」不包含 {base}")


def _scripts(ctx: CheckContext) -> list[str]:
    """模型能运行的脚本。没列出的 .py 只会被导入，里面的内联元数据不起作用。"""
    skill = ctx.package.facts.manifest.get("skill", {})
    return [f"{ctx.skill_directory}/{script['path']}" for script in skill.get("scripts", [])]


def inspect(ctx: CheckContext) -> list[Finding]:
    runtime = ctx.package.facts.manifest["runtime"]
    base = str(runtime["base"])
    declared = _declared(runtime.get("requires", []), _Place("manifest.json"))
    findings: list[Finding] = []
    for path in _scripts(ctx):
        try:
            metadata = read_script_metadata(ctx.text(path))
        except ScriptMetadataError as exc:
            findings.append(_Place(path).error("script-metadata", str(exc)))
            continue
        if metadata is not None:
            place = _Place(path, metadata.line)
            findings += _python_findings(metadata, place, ctx, base)
            declared += _declared(metadata.dependencies, place)
    if declared:
        found = _load(ctx.settings.runtimes_file, base)
        findings += [item for entry in declared for item in _dependency_findings(entry, found)]
    return findings


async def check(ctx: CheckContext) -> list[Finding]:
    return await asyncio.to_thread(inspect, ctx)


CHECKER = Checker(name="runtime", version="1", check=check)
