"""Celery 入口：worker 按 include 导入本模块，这里导入各子包的任务模块完成注册。

任务名统一以 app.knowledge.tasks. 开头（见 app.knowledge.task_names），和函数在哪个文件无关。
"""

from __future__ import annotations

from app.knowledge import eval_tasks
from app.knowledge.ingest import figure_tasks, ocr_tasks, tasks
from app.knowledge.spaces import tasks as space_tasks

REGISTERED_TASK_MODULES = (tasks, ocr_tasks, figure_tasks, space_tasks, eval_tasks)
