import { Cpu } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import { defaultCodeConfig } from './code';
import CodeCard from './CodeCard.vue';
import CodePanel from './CodePanel.vue';

/**
 * 代码节点（executor-v1.md 第 9 节，M3）：在 executor 的沙箱里跑一段 Python 的 main，输出是声明的那些；
 * 出口 out，选了失败分支时多一个 error。对话型、任务型都能用，能放进容器，支持错误策略。
 * 后端是 app/agent/dsl/nodes/code.py；默认配置同共用样例 default-configs.json。
 */
export const codeSpec = defineNodeSpec({
  type: 'code',
  milestone: 'M3',
  icon: Cpu,
  idPrefix: 'code',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: true,
  defaultConfig: defaultCodeConfig,
  outlets: (config) => handlesOf('code', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('code', config, ctx.kind),
  card: CodeCard,
  panel: CodePanel,
});

registerNode(codeSpec);
