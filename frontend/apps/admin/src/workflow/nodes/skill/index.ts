import { Notebook } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import { defaultSkillConfig } from './defaults';
import SkillCard from './SkillCard.vue';
import SkillPanel from './SkillPanel.vue';

/**
 * 技能节点（store-v1.md 第 11 节）：让模型按这个智能体绑的一个技能的说明做事。输出 text（最后的回复）、
 * files（产出的文件），设了结构化输出时另有 data。运行框架固定是 agent-loop/2，不在配置里。
 * 后端是 app/agent/dsl/nodes/skill.py；默认配置见 defaults.ts。
 */
export const skillSpec = defineNodeSpec({
  type: 'skill',
  milestone: 'M4',
  icon: Notebook,
  idPrefix: 'skill',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: true,
  defaultConfig: defaultSkillConfig,
  outlets: (config) => handlesOf('skill', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('skill', config, ctx.kind),
  card: SkillCard,
  panel: SkillPanel,
});

registerNode(skillSpec);
