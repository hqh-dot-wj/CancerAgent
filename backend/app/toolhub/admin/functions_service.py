"""函数工具的后台接口（docs/design/executor-v1.md 10.2–10.8），api/functions.py 的业务入口。

读写经 ctx.stores（函数工具的草稿、版本在 stores.functions），连 executor 经 ctx.functions
（execution/function_runs.py 的 FunctionExecutor，没装配时 503 EXECUTOR_UNAVAILABLE）。按职责分在：
- function_drafts.py：新建、读草稿、改草稿；
- function_trial.py：从代码生成（analyze）、试运行；
- function_publish.py：发布、版本列表、某个版本、回滚；
- function_config.py：工具级的配置和密钥。
校验规则在 function_schema.py（可移植子集、config_schema、allowed_domains）、function_values.py
（配置值和密钥）、function_analysis.py（analyze 的结果、签名核对）。
"""

from __future__ import annotations

from app.toolhub.admin.function_config import update_config
from app.toolhub.admin.function_drafts import create_function_tool, get_draft, update_draft
from app.toolhub.admin.function_publish import (
    activate_version,
    get_version,
    list_versions,
    publish_function,
)
from app.toolhub.admin.function_trial import analyze_source, test_function

__all__ = [
    "activate_version",
    "analyze_source",
    "create_function_tool",
    "get_draft",
    "get_version",
    "list_versions",
    "publish_function",
    "test_function",
    "update_config",
    "update_draft",
]
