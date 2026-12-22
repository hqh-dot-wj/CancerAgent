"""人工输入节点的取值校验（docs/design/agent-v1.md 第 3.3、26 节）：结构校验第 7 步的一部分。

按钮的 id 就是出口名，保留名和重复在第 1 步查（structure.py 的 _outlet_ids）。这里查：

- 至少一个按钮：默认配置没有按钮，数量下限交给校验，同条件分支；按钮的文字必填；
- 字段同字段声明（第 3.1 节）：名字的格式和重复，不能叫 action；类型限 string、number、
  boolean、array[string]；默认值是常量时要符合类型，是引用时由引用校验（refs.py）查类型。

不能放进容器：M2.3 还没有容器，填了 parent_id 的在第 3 步按 FEATURE_UNAVAILABLE 报；
M2.4 起在那里报 CONTAINER_NODE_FORBIDDEN。
"""

from __future__ import annotations

from app.agent.dsl.nodes import (
    HUMAN_INPUT_FIELD_TYPES,
    HUMAN_INPUT_RESERVED_NAMES,
    HumanInputConfig,
)
from app.agent.enums import AgentKind
from app.agent.validation.common import Found, check_fields, require_items, require_text

__all__ = ["ACTIONS_PATH", "FIELDS_PATH", "human_input_values"]

ACTIONS_PATH = "/config/actions"
FIELDS_PATH = "/config/fields"


def human_input_values(config: HumanInputConfig, kind: AgentKind, found: Found) -> None:
    require_items(found, ACTIONS_PATH, config.actions)
    for index, action in enumerate(config.actions):
        require_text(found, f"{ACTIONS_PATH}/{index}/label", action.label)
    check_fields(
        found,
        FIELDS_PATH,
        config.fields,
        allowed=HUMAN_INPUT_FIELD_TYPES,
        reserved=HUMAN_INPUT_RESERVED_NAMES,
    )
