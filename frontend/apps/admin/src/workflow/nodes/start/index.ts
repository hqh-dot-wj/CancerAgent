import { VideoPlay } from '@element-plus/icons-vue';
import { HANDLE_OUT, startOutputs } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import StartCard from './StartCard.vue';
import StartPanel from './StartPanel.vue';

/**
 * 开始节点（agent-v1.md 第 3.2 节）：运行的输入，id 固定为 start，整张图恰好一个。
 * 后端是 app/agent/dsl/nodes/start.py；默认配置同共用样例 default-configs.json，和智能体类型无关
 * （任务型新建时带的 input 字段是后端 default_graph 给的，不在这里）。
 * 对话型固定有 query、files，输入字段不能和它们重名；files 在 M5 之前恒为空，变量选择器不列它。
 */
export const startSpec = defineNodeSpec({
  type: 'start',
  milestone: 'M2.1',
  icon: VideoPlay,
  idPrefix: 'start',
  kinds: ['chat', 'task'],
  singleton: true,
  allowInContainer: false,
  supportsErrorPolicy: false,
  defaultConfig: () => ({ inputs: [] }),
  outlets: () => [{ id: HANDLE_OUT }],
  outputs: (config, ctx) => startOutputs(config, ctx.kind),
  card: StartCard,
  panel: StartPanel,
});

registerNode(startSpec);
