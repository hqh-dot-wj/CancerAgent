"""tests/helpers/agentpkg.py 造出来的包真的合规，而且和平台自己算的一致。

别的测试拿它当「好包」用，还拿它独立算的摘要值核对平台：这里先证明它没造错。
"""

from __future__ import annotations

import pytest

from app.toolhub.packages.rules import PackageRejected, inspect_package
from tests.helpers.agentpkg import (
    SamplePackage,
    flip_byte,
    function_package,
    operation,
    png_icon,
    skill_package,
)

pytestmark = pytest.mark.unit

SAMPLES = {
    "函数包": function_package(),
    "函数包，各项都写": function_package(
        "1.2.0-rc.1",
        operations=[operation(), operation("send_note", side_effect=True)],
        permissions={"network": ["api.example.com"], "limits": {"timeoutSeconds": 60}},
        files={"README.md": "# 说明\n", "icon.png": png_icon()},
    ),
    "技能包": skill_package(),
}


@pytest.mark.parametrize("sample", SAMPLES.values(), ids=SAMPLES.keys())
def test_samples_pass_the_package_rules(sample: SamplePackage) -> None:
    package = inspect_package(sample.data)
    assert (package.identity.package_id, package.identity.version) == (sample.id, sample.version)
    assert (package.sha256, package.size) == (sample.sha256, sample.size)
    assert package.facts.manifest == sample.manifest
    assert package.facts.risk == sample.risk
    assert package.facts.permissions == sample.permissions
    assert package.facts.permissions_sha256 == sample.permissions_sha256


def test_flipped_byte_breaks_the_package() -> None:
    """改一个字节：包不再合规，摘要也变了。"""
    sample = function_package()
    broken = flip_byte(sample.data)
    assert len(broken) == sample.size
    assert broken != sample.data
    with pytest.raises(PackageRejected):
        inspect_package(broken)
