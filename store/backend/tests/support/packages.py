"""现造测试用的包：清单、文件和 zip。内容都是最小的示例代码，不碰外部网络。"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Mapping
from typing import Any

FUNCTION_ID = "com.example/echo-tool"
SKILL_ID = "com.example/weekly-report"

_FUNCTION_SOURCE = """def run(text: str) -> dict:
    return {"text": text}
"""
_SCRIPT_SOURCE = """import sys

print(" ".join(sys.argv[1:]))
"""
_SKILL_MD = """---
name: weekly-report
description: 按给定的数据写一份周报
---

# 写周报

1. 读 references/format.md，了解格式。
2. 运行 render 脚本生成文件。
"""


def function_manifest(**overrides: Any) -> dict[str, Any]:
    """L0 的函数包：一个没有副作用的操作，不联网。"""
    manifest: dict[str, Any] = {
        "schemaVersion": 1,
        "id": FUNCTION_ID,
        "version": "1.0.0",
        "type": "function",
        "displayName": "回声",
        "summary": "把输入的文字原样返回",
        "license": "Apache-2.0",
        "platform": ">=1.0,<2",
        "runtime": {"base": "python-3.13"},
        "operations": [
            {
                "name": "echo",
                "entry": "echo_tool.main:run",
                "description": "原样返回一段文字",
                "inputSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["text"],
                    "properties": {"text": {"type": "string"}},
                },
                "sideEffect": False,
            }
        ],
    }
    return manifest | overrides


def skill_manifest(**overrides: Any) -> dict[str, Any]:
    """L2 的技能包：一个有副作用的脚本，不联网。"""
    manifest: dict[str, Any] = {
        "schemaVersion": 1,
        "id": SKILL_ID,
        "version": "1.0.0",
        "type": "skill",
        "displayName": "写周报",
        "summary": "按给定的数据写一份周报",
        "license": "MIT",
        "platform": ">=1.0,<2",
        "runtime": {"base": "python-3.13"},
        "skill": {
            "name": "weekly-report",
            "scripts": [{"name": "render", "path": "scripts/render.py", "sideEffect": True}],
        },
    }
    return manifest | overrides


def zip_bytes(files: Mapping[str, str | bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return buffer.getvalue()


def _with_manifest(
    manifest: Mapping[str, Any], files: Mapping[str, str], extra: Mapping[str, str | bytes] | None
) -> bytes:
    content = json.dumps(manifest, ensure_ascii=False)
    return zip_bytes({"manifest.json": content, **files, **(extra or {})})


def function_package(
    manifest: Mapping[str, Any] | None = None, extra: Mapping[str, str | bytes] | None = None
) -> bytes:
    """extra 里的同名文件会替换默认的。"""
    files = {
        "README.md": "# 回声\n",
        "src/echo_tool/__init__.py": "",
        "src/echo_tool/main.py": _FUNCTION_SOURCE,
    }
    return _with_manifest(manifest or function_manifest(), files, extra)


def skill_package(
    manifest: Mapping[str, Any] | None = None, extra: Mapping[str, str | bytes] | None = None
) -> bytes:
    root = "skills/weekly-report"
    files = {
        "README.md": "# 写周报\n",
        f"{root}/SKILL.md": _SKILL_MD,
        f"{root}/scripts/render.py": _SCRIPT_SOURCE,
        f"{root}/references/format.md": "三段：进展、风险、下周计划。\n",
    }
    return _with_manifest(manifest or skill_manifest(), files, extra)
