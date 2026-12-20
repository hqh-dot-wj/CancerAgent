"""编译仓库根 protos/ 下的 .proto 契约到各独立服务目录（生成 *_pb2.py 与 *_pb2.pyi）。

用法：uv run --directory backend python ../scripts/gen_proto.py
"""

from __future__ import annotations

import pathlib
import sys

from grpc_tools import protoc

ROOT = pathlib.Path(__file__).resolve().parents[1]
PROTO_ROOT = ROOT / "protos"

# 各独立可部署服务分别保留一份编译产物，保持物理部署隔离
OUTPUT_TARGETS: list[pathlib.Path] = [
    ROOT / "backend" / "app" / "core" / "transport" / "generated",
    ROOT / "executor" / "app" / "generated",
]


def _ensure_package_inits(base_dir: pathlib.Path) -> None:
    for directory in [base_dir, *(p for p in base_dir.rglob("*") if p.is_dir())]:
        init_file = directory / "__init__.py"
        if not init_file.exists():
            init_file.write_text(
                '"""由 scripts/gen_proto.py 自动生成的 Protobuf 包目录。"""\n', encoding="utf-8"
            )


def compile_all() -> int:
    proto_files = sorted(PROTO_ROOT.rglob("*.proto"))
    if not proto_files:
        print(f"未在 {PROTO_ROOT} 找到任何 .proto 文件", file=sys.stderr)
        return 1

    for target in OUTPUT_TARGETS:
        target.mkdir(parents=True, exist_ok=True)
        args = [
            "grpc_tools.protoc",
            f"-I{PROTO_ROOT}",
            f"--python_out={target}",
            f"--pyi_out={target}",
            *(str(p) for p in proto_files),
        ]
        rc = protoc.main(args)
        if rc != 0:
            print(f"protoc 编译失败 (exit={rc}) -> {target}", file=sys.stderr)
            return rc
        _ensure_package_inits(target)
        print(f"已编译 {len(proto_files)} 个 .proto 契约 -> {target.relative_to(ROOT).as_posix()}")

    return 0


if __name__ == "__main__":
    raise SystemExit(compile_all())
