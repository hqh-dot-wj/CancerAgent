import { Share } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import IfElseCard from './IfElseCard.vue';
import IfElsePanel from './IfElsePanel.vue';

/**
 * 条件分支（agent-v1.md 第 2.7、3.2 节）：按顺序判断各分支，第一个成立的走它的出口，都不成立走 else。
 * 后端是 app/agent/dsl/nodes/if_else.py；默认配置同共用样例 default-configs.json（没有分支，只有 else）。
 * 出口是各分支的 id 加 else，显示名由卡片写（「如果」「否则如果」和条件摘要）；没有输出。
 */
export const ifElseSpec = defineNodeSpec({
  type: 'if_else',
  milestone: 'M2.2',
  icon: Share,
  idPrefix: 'if',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: false,
  defaultConfig: () => ({ cases: [] }),
  outlets: (config) => handlesOf('if_else', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('if_else', config, ctx.kind),
  card: IfElseCard,
  panel: IfElsePanel,
});

registerNode(ifElseSpec);
