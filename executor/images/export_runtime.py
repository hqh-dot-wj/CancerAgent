"""从运行镜像里导出运行环境清单 runtime.json（docs/design/store-v1.md 8.3）。

在仓库根目录跑（相对路径按 executor/ 算，所以输出文件写绝对路径）：
    uv run --directory executor python -m images.export_runtime <镜像> <输出文件>

仓库上传检查时按这份文件查包的依赖（STORE_RUNTIMES_FILE），要和线上 executor 的运行镜像一致，
所以从构建好的镜像里导出，不在本机现算。镜像里的库变了就重新导出一次。
读镜像、查写法都用 executor 自检的那一套：建一个容器、不启动，读完就删。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from app.runtimes import RUNTIME_FILE, ManifestError, RuntimeManifest, parse_manifest
from app.sandbox.docker import DockerDriver
from app.sandbox.driver import DriverError

LABELS = {"agentplatform.export": "runtime"}
ARGUMENT_COUNT = 2


async def read_from_image(image: str) -> bytes:
    driver = DockerDriver()
    try:
        return await driver.read_image_file(image, RUNTIME_FILE, LABELS)
    finally:
        await driver.close()


def export(image: str, target: Path) -> RuntimeManifest:
    """写进 target 的就是镜像里那份文件的原样字节；写法不对时不写。"""
    raw = asyncio.run(read_from_image(image))
    runtime = parse_manifest(raw)
    target.write_bytes(raw)
    return runtime


def main(argv: list[str]) -> int:
    if len(argv) != ARGUMENT_COUNT:
        print("用法：python -m images.export_runtime <镜像> <输出文件>", file=sys.stderr)
        return 1
    try:
        runtime = export(argv[0], Path(argv[1]))
    except (DriverError, ManifestError) as exc:
        print(f"导出不了运行环境清单：{exc}", file=sys.stderr)
        return 1
    print(f"{runtime.name}：Python {runtime.python_version}，{len(runtime.distributions)} 个发行版")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
