import { Filter } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec } from '../spec';
import ParameterExtractorCard from './ParameterExtractorCard.vue';
import ParameterExtractorPanel from './ParameterExtractorPanel.vue';

/**
 * 参数提取（agent-v1.md 第 3.2 节）：让模型从文本里提取声明的参数。
 * 后端是 app/agent/dsl/nodes/parameter_extractor.py；默认配置同共用样例 default-configs.json（还没有参数）。
 * 出口 out；输出是每个参数一个同名输出（名字空着的不算），另有 missing（没提取到的必填参数）。
 */
export const parameterExtractorSpec = defineNodeSpec({
  type: 'parameter_extractor',
  milestone: 'M2.2',
  icon: Filter,
  idPrefix: 'ext',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: true,
  defaultConfig: () => ({
    model: {
      model_or_route: null,
      params: { temperature: null, top_p: null, reasoning_effort: null },
    },
    query: '',
    parameters: [],
    instruction: '',
  }),
  outlets: (config) => handlesOf('parameter_extractor', config).map((id) => ({ id })),
  outputs: (config, ctx) => outputsOf('parameter_extractor', config, ctx.kind),
  card: ParameterExtractorCard,
  panel: ParameterExtractorPanel,
});

registerNode(parameterExtractorSpec);
