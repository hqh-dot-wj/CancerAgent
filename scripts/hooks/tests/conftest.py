"""钩子以脚本方式运行（sys.path[0] 是 scripts/hooks），测试里同样把这个目录放进导入路径。

运行：uv run --python 3.13 --with pytest pytest scripts/hooks/tests -q
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
