"""检查器镜像里装的，和代码里写的是同一个版本（docs/design/store-v1.md 4.6）。

只读 Dockerfile.checker 和 scanners/ 里的锁文件，不构建。
"""

from __future__ import annotations

import re

import pytest

from app.checker.checks import guarddog, secrets, skill_scan
from tests.support.checks import BACKEND_ROOT

pytestmark = pytest.mark.unit

SCANNERS = BACKEND_ROOT / "scanners"
DOCKERFILE = (BACKEND_ROOT / "Dockerfile.checker").read_text("utf-8")
_PINNED = re.compile(r"[a-z0-9.-]+(?:\[[a-z0-9,-]+\])?==[^\s;]+")


def lock_text(name: str) -> str:
    return (SCANNERS / f"{name}.lock").read_text("utf-8")


def requirements(name: str) -> dict[str, str]:
    """锁文件里的每一条：包名 → 这一条的全文。"""
    text = "\n".join(line for line in lock_text(name).split("\n") if not line.startswith("#"))
    entries = [item for item in re.split(r"\n(?=\S)", text) if item.strip()]
    return {entry.partition("==")[0]: entry for entry in entries}


@pytest.mark.parametrize(
    ("lock", "package", "version"),
    [
        ("guarddog", "guarddog", guarddog.TOOL.version),
        ("skill-scanner", "cisco-ai-skill-scanner", skill_scan.TOOL.version),
    ],
)
def test_python_scanners_match_the_code(lock: str, package: str, version: str) -> None:
    pinned = requirements(lock)[package].partition(" ")[0]
    assert pinned == f"{package}=={version}"
    assert f"\n{pinned}\n" in (SCANNERS / f"{lock}.in").read_text("utf-8")


def test_gitleaks_matches_the_code() -> None:
    """两种架构都是同一个版本，都带校验和。"""
    found = re.findall(
        r"ADD --checksum=sha256:([0-9a-f]{64}) \\\n\s+(https://github\.com/gitleaks/\S+)",
        DOCKERFILE,
    )
    version = secrets.TOOL.version
    base = f"https://github.com/gitleaks/gitleaks/releases/download/v{version}/gitleaks_{version}"
    assert [url for _, url in found] == [
        f"{base}_linux_x64.tar.gz",
        f"{base}_linux_arm64.tar.gz",
    ]
    assert len({checksum for checksum, _ in found}) == 2


@pytest.mark.security
@pytest.mark.parametrize("lock", ["guarddog", "skill-scanner"])
def test_every_locked_package_has_a_version_and_hashes(lock: str) -> None:
    entries = requirements(lock)
    assert len(entries) > 10
    for entry in entries.values():
        assert _PINNED.match(entry), entry
        assert "--hash=sha256:" in entry


@pytest.mark.security
def test_llm_clients_are_not_installed() -> None:
    """不开 LLM 评审，连客户端也不装。"""
    lines = (SCANNERS / "skill-scanner.excludes").read_text("utf-8").split("\n")
    excluded = {line for line in lines if line and not line.startswith("#")}
    assert {"litellm", "openai", "anthropic"} <= excluded
    assert not excluded & requirements("skill-scanner").keys()


@pytest.mark.security
def test_base_images_are_pinned_by_digest() -> None:
    images = re.findall(r"^FROM (\S+)(?: AS (\S+))?$", DOCKERFILE, re.MULTILINE)
    stages = {name for _, name in images if name}
    for image, _ in images:
        is_stage = image == "scratch" or image in stages or image == "gitleaks-${TARGETARCH}"
        assert is_stage or re.search(r"@sha256:[0-9a-f]{64}$", image), image
    assert set(re.findall(r"--from=(\S+)", DOCKERFILE)) <= stages
