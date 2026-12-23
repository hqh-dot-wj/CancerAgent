"""仓库里 executor 的运行器（executor/runner）：测平台和它各写一份的规则、格式对不对得上。

它不是后端的依赖，按路径导入。放在 sys.path 的末尾：executor 也有一个叫 app 的包，不能盖过后端的。
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType

EXECUTOR_ROOT = Path(__file__).resolve().parents[3] / "executor"


def runner_module(name: str) -> ModuleType:
    """executor/runner 下的一个模块。"""
    root = str(EXECUTOR_ROOT)
    if root not in sys.path:
        sys.path.append(root)
    return importlib.import_module(f"runner.{name}")
