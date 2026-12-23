"""生成运行环境清单（docs/design/store-v1.md 8.3）：Dockerfile 里装好库以后跑，写成 runtime.json。

python3.13 -I -B runtime_manifest.py <输出文件>

内容是运行环境名、Python 版本和装着的全部发行版，不含 pip 这类构建工具。executor 从镜像里读它，
平台和仓库按它检查包的 runtime.requires，所以名字写成 PEP 503 的规范写法，按名字排序：
内容一样，文件就一样，重新导出（images/export_runtime.py）后看得出变了什么。
"""

from __future__ import annotations

import importlib.metadata
import json
import re
import sys

BUILD_TOOLS = frozenset({"pip", "setuptools", "wheel"})
SEPARATORS = re.compile(r"[-_.]+")


def installed() -> dict[str, str]:
    """装着的发行版：规范写法的名字 → 版本。"""
    found: dict[str, str] = {}
    for item in importlib.metadata.distributions():
        name = SEPARATORS.sub("-", item.metadata["Name"]).lower()
        if name in found:
            raise SystemExit(f"{name} 装了两份")
        found[name] = item.version
    return {name: found[name] for name in sorted(found.keys() - BUILD_TOOLS)}


def manifest() -> dict[str, object]:
    info = sys.version_info
    return {
        "name": f"python-{info.major}.{info.minor}",
        "python_version": f"{info.major}.{info.minor}.{info.micro}",
        "distributions": [
            {"name": name, "version": version} for name, version in installed().items()
        ],
    }


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("用法：python3.13 -I -B runtime_manifest.py <输出文件>", file=sys.stderr)
        return 1
    with open(argv[0], "w", encoding="utf-8", newline="\n") as stream:
        json.dump(manifest(), stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
