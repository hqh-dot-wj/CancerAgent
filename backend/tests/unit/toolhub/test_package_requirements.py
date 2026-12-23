"""清单的 runtime 能不能由运行环境满足（docs/design/store-v1.md 8.3）。"""

from __future__ import annotations

import pytest

from app.toolhub.packages.ports import RuntimeEnvironment
from app.toolhub.packages.requirements import unmet_requirements

pytestmark = pytest.mark.unit

RUNTIME = RuntimeEnvironment(
    name="python-3.13",
    python_version="3.13.1",
    distributions={
        "httpx": "0.28.1",
        "python-docx": "1.2.0",
        "numpy": "2.0.0rc1",
        "odd": "not-a-version",
    },
)
OTHER = RuntimeEnvironment("python-3.14", "3.14.0", {"httpx": "1.0.0"})


def _manifest(*requires: str, base: str = "python-3.13") -> dict[str, object]:
    return {"base": base, "requires": list(requires)}


@pytest.mark.parametrize(
    "requires",
    [
        (),
        ("httpx",),
        ("httpx>=0.27,<1",),
        ("Python_Docx==1.2.0",),  # 名字按 PEP 503 比
        ("numpy>=2.0.0rc1",),
        ("numpy",),  # 装的是预发布版也算数
        ("httpx[http2]>=0.27",),  # extras 由审核的人核对
    ],
)
def test_satisfied(requires: tuple[str, ...]) -> None:
    assert unmet_requirements(_manifest(*requires), [RUNTIME]) == []


def test_requires_is_optional() -> None:
    assert unmet_requirements({"base": "python-3.13"}, [RUNTIME]) == []


@pytest.mark.parametrize(
    ("requirement", "reason"),
    [
        ("pandas", "没有 pandas"),
        ("httpx>=1", "httpx 是 0.28.1，不满足「httpx>=1」"),
        ("numpy>=2.0.0", "numpy 是 2.0.0rc1，不满足「numpy>=2.0.0」"),
        ("odd", "odd 是 not-a-version，不满足「odd」"),
        ("httpx>=>=1", "「httpx>=>=1」的写法不认识"),
        ("httpx ; python_version > '3'", "「httpx ; python_version > '3'」不能带地址和环境标记"),
        (
            "httpx @ https://pkg.test/x.whl",
            "「httpx @ https://pkg.test/x.whl」不能带地址和环境标记",
        ),
    ],
)
def test_unsatisfied_with_reason(requirement: str, reason: str) -> None:
    assert unmet_requirements(_manifest(requirement), [RUNTIME]) == [reason]


def test_every_unmet_requirement_is_listed() -> None:
    reasons = unmet_requirements(_manifest("pandas", "httpx", "lxml"), [RUNTIME])
    assert reasons == ["没有 pandas", "没有 lxml"]


def test_base_must_be_an_available_runtime() -> None:
    """别的环境满足也不算：包要在清单写的那个环境里跑。"""
    reasons = unmet_requirements(_manifest("httpx>=1"), [RUNTIME, OTHER])
    assert reasons == ["httpx 是 0.28.1，不满足「httpx>=1」"]
    assert unmet_requirements(_manifest(base="python-3.12"), [RUNTIME]) == [
        "没有运行环境 python-3.12"
    ]


def test_without_base_any_runtime_will_do() -> None:
    """仓库目录里没有 base。"""
    assert unmet_requirements({"requires": ["httpx>=1"]}, [RUNTIME, OTHER]) == []
    assert unmet_requirements({"requires": ["pandas"]}, [RUNTIME, OTHER]) == ["没有 pandas"]
    assert unmet_requirements({"requires": []}, []) == ["没有可用的运行环境"]
