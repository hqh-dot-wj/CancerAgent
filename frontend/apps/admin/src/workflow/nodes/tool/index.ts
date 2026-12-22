import { Tools } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import ToolCard from './ToolCard.vue';
import ToolPanel from './ToolPanel.vue';

/**
 * 工具节点（agent-v1.md 第 3.3 节）：调这个智能体上一个工具绑定里的一项操作。
 * 后端是 app/agent/dsl/nodes/tool.py；默认配置同共用样例 default-configs.json（还没选绑定和操作）。
 * 输出 text、json，加 output_fields：选操作、刷新输出时按操作的输出结构算（tool-output-fields.json）。
 */
export const toolSpec = defineNodeSpec({
  type: 'tool',
  milestone: 'M2.3',
  icon: Tools,
  idPrefix: 'tool',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: true,
  defaultConfig: () => ({
    binding_id: '',
    operation: '',
    arguments: {},
    timeout_ms: null,
    output_fields: [],
  }),
  outlets: (config) => handlesOf('tool', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('tool', config, ctx.kind),
  card: ToolCard,
  panel: ToolPanel,
});

registerNode(toolSpec);
