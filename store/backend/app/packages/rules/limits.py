"""包的各种上限（docs/design/store-v1.md 3.1、3.2、3.4、3.5）。"""

from __future__ import annotations

KIB = 1024
MIB = 1024 * KIB

PACKAGE_MAX_BYTES = 8 * MIB
UNPACKED_MAX_BYTES = 32 * MIB
FILE_MAX_BYTES = 8 * MIB
ENTRIES_MAX = 500  # 目录也算
RATIO_MAX = 100  # 解压后的大小 / 压缩后的大小

PATH_DEPTH_MAX = 8  # 文件名也算一层
SEGMENT_MAX_BYTES = 100

MANIFEST_MAX_BYTES = 64 * KIB
README_MAX_BYTES = 64 * KIB
SKILL_MD_MAX_BYTES = 64 * KIB
FRONTMATTER_MAX_BYTES = 16 * KIB
ICON_MAX_BYTES = 256 * KIB
# 设计里没有这一条：256 KiB 的 PNG 也能声明成几万像素见方，浏览器显示一次要占几个 GB 内存
ICON_EDGE_MAX = 2048
# 设计里也没有：整个包里 Office 文件的部件数，和要解析的 XML（类型声明、关系文件）解开后的大小
OFFICE_PARTS_MAX = 20_000
OFFICE_XML_MAX_BYTES = 16 * MIB


def shown_size(limit: int) -> str:
    return f"{limit // MIB} MiB" if limit >= MIB else f"{limit // KIB} KiB"
