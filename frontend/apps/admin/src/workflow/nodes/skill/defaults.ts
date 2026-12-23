import { limitDefaults, SKILL_LIMIT_SPECS } from '../../controls/bounds';
import { emptyModelSelection } from '../../controls/modelChoices';
import type { NodeConfigOf } from '../../dsl/types';

/**
 * 技能节点的默认配置：同共用样例 default-configs.json，技能、模型、说明都留空，发布前要填。
 * 新建节点用它；草稿里的节点缺了 config 时面板按它显示（同后端的默认值）。
 */
export function defaultSkillConfig(): NodeConfigOf<'skill'> {
  return {
    skill_binding_id: '',
    model: emptyModelSelection(),
    instruction: '',
    files: null,
    limits: limitDefaults(SKILL_LIMIT_SPECS),
    output_schema: null,
  };
}
