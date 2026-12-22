import { Finished } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import EndCard from './EndCard.vue';
import EndPanel from './EndPanel.vue';

/**
 * 结束节点（agent-v1.md 第 3.2 节）：只有任务型能用，恰好一个，没有出口。
 * 后端是 app/agent/dsl/nodes/end.py；默认配置同共用样例 default-configs.json。
 * 输出的类型同所引用的变量，这里推不出来，记作 null；可用变量里的类型由 dsl/scope.ts 按图补上。
 */
export const endSpec = defineNodeSpec({
  type: 'end',
  milestone: 'M2.1',
  icon: Finished,
  idPrefix: 'end',
  kinds: ['task'],
  singleton: true,
  allowInContainer: false,
  supportsErrorPolicy: false,
  defaultConfig: () => ({ outputs: [] }),
  outlets: (config) => handlesOf('end', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('end', config, ctx.kind),
  card: EndCard,
  panel: EndPanel,
});

registerNode(endSpec);
