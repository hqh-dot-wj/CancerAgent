import { Tickets } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import TemplateCard from './TemplateCard.vue';
import TemplatePanel from './TemplatePanel.vue';

/**
 * 模板节点（agent-v1.md 第 3.2 节）：把变量拼成一段文字，输出 output（string）。
 * 后端是 app/agent/dsl/nodes/template.py；默认配置同共用样例 default-configs.json。
 */
export const templateSpec = defineNodeSpec({
  type: 'template',
  milestone: 'M2.2',
  icon: Tickets,
  idPrefix: 'tpl',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: false,
  defaultConfig: () => ({ template: '' }),
  outlets: (config) => handlesOf('template', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('template', config, ctx.kind),
  card: TemplateCard,
  panel: TemplatePanel,
});

registerNode(templateSpec);
