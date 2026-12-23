"""技能的三个内置函数的名字（docs/design/store-v1.md 10.2）。

运行框架 agent-loop/2 用这三个名字把技能交给模型；别的函数不能叫这些名字。
技能整体绑定，不逐个选脚本：绑定里的脚本都经 run_skill_script 运行，函数名就是它。
"""

from __future__ import annotations

ACTIVATE_SKILL = "activate_skill"
READ_SKILL_FILE = "read_skill_file"
RUN_SKILL_SCRIPT = "run_skill_script"
SKILL_FUNCTION_NAMES = (ACTIVATE_SKILL, READ_SKILL_FILE, RUN_SKILL_SCRIPT)
