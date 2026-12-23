"""python -m app.egress_proxy：起沙箱出口代理（docs/design/executor-v1.md 6.2）。

以 egress 用户运行，不在 docker 组；只导入本包和标准库。
"""

from __future__ import annotations

import sys

from app.egress_proxy.server import main

if __name__ == "__main__":
    sys.exit(main())
