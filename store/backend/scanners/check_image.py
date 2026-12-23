"""构建检查器镜像的最后一步（../Dockerfile.checker）：断网跑一遍完整的检查，八项都要跑得起来。

样本是一个最小的合规技能包，所以每一项都应该是 passed；有一项出错就构建失败，不会等到上线才发现。
"""

from __future__ import annotations

import asyncio
import io
import json
import zipfile

from app.checker.launch import check_in_process
from app.checker.settings import CheckerSettings
from app.enums import CheckResult

_MANIFEST = {
    "schemaVersion": 1,
    "id": "com.example/image-check",
    "version": "1.0.0",
    "type": "skill",
    "displayName": "镜像自检",
    "summary": "构建检查器镜像时用的示例",
    "license": "MIT",
    "platform": ">=1.0,<2",
    "runtime": {"base": "python-3.13"},
    "skill": {
        "name": "image-check",
        "scripts": [{"name": "echo", "path": "scripts/echo.py", "sideEffect": False}],
    },
}
_FILES = {
    "manifest.json": json.dumps(_MANIFEST, ensure_ascii=False),
    "skills/image-check/SKILL.md": (
        "---\nname: image-check\ndescription: 原样输出命令行参数，用来确认检查器都跑得起来\n---\n\n"
        "# 自检\n\n运行 echo 脚本。\n"
    ),
    "skills/image-check/scripts/echo.py": 'import sys\n\nprint(" ".join(sys.argv[1:]))\n',
}


def _package() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in _FILES.items():
            archive.writestr(path, content)
    return buffer.getvalue()


def main() -> None:
    report = asyncio.run(check_in_process(_package(), CheckerSettings()))
    for item in report.results:
        print(item.checker, item.checker_version, item.result, *(f.message for f in item.findings))
    if any(item.result is not CheckResult.PASSED for item in report.results):
        raise SystemExit("有检查器没有通过示例包，镜像不能用")


if __name__ == "__main__":
    main()
