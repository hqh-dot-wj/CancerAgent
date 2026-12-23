"""导出仓库接口的 OpenAPI 到 docs/api/store-openapi.json，store-web 的接口类型从它生成。

在 store/backend 下运行：uv run python -m scripts.export_openapi
加 --check 时只比对，不一致返回 1（CI 查漂移用）。
"""

from __future__ import annotations

import argparse
import json
import pathlib

from app.main import create_app

ROOT = pathlib.Path(__file__).resolve().parents[3]
DEFAULT_OUTPUT = ROOT / "docs" / "api" / "store-openapi.json"


def render_openapi() -> str:
    schema = create_app(validate_settings_on_startup=False).openapi()
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出或校验仓库接口的 OpenAPI")
    parser.add_argument("--output", type=pathlib.Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true", help="只比对，不一致返回 1")
    args = parser.parse_args(argv)

    rendered = render_openapi()
    output: pathlib.Path = args.output
    if args.check:
        same = output.exists() and output.read_text(encoding="utf-8") == rendered
        print(f"仓库接口契约{'一致' if same else '已漂移，请重新导出'}: {output}")
        return 0 if same else 1
    output.parent.mkdir(parents=True, exist_ok=True)
    # 仓库统一 LF：Windows 上不指定 newline 会写成 CRLF
    output.write_text(rendered, encoding="utf-8", newline="\n")
    print(f"已导出仓库接口契约: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
