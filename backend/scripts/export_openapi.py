"""导出后端 OpenAPI 规范到 docs/api/openapi.json（前后端唯一契约源）。

支持 `--check` 模式供 CI 检测契约漂移。
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.main import create_app  # noqa: E402

DEFAULT_OUTPUT = ROOT / "docs" / "api" / "openapi.json"


def render_openapi() -> str:
    application = create_app(validate_settings_on_startup=False)
    schema = application.openapi()
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出或校验后端 OpenAPI 契约文件")
    parser.add_argument("--output", type=pathlib.Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--check",
        action="store_true",
        help="仅比对当前导出结果与目标文件是否一致，不一致返回非零退出码",
    )
    args = parser.parse_args(argv)

    rendered = render_openapi()
    output_path: pathlib.Path = args.output

    if args.check:
        if not output_path.exists():
            print(f"OpenAPI 契约文件缺失: {output_path}", file=sys.stderr)
            return 1
        existing = output_path.read_text(encoding="utf-8")
        if existing != rendered:
            print(
                f"OpenAPI 契约已漂移，请重新运行导出脚本并同步生成前端类型: {output_path}",
                file=sys.stderr,
            )
            return 1
        print(f"OpenAPI 契约一致: {output_path}")
        return 0

    output_path.parent.mkdir(parents=True, exist_ok=True)
    # 仓库统一 LF：Windows 上不指定 newline 会写成 CRLF
    output_path.write_text(rendered, encoding="utf-8", newline="\n")
    print(f"已导出 OpenAPI 契约: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
