import { Guide } from '@element-plus/icons-vue';
import { handlesOf, outputsOf } from '../../dsl/nodeIo';
import { registerNode } from '../registry';
import { defineNodeSpec, type OutletSpec } from '../spec';
import QuestionClassifierCard from './QuestionClassifierCard.vue';
import QuestionClassifierPanel from './QuestionClassifierPanel.vue';

/**
 * 问题分类（agent-v1.md 第 3.2 节）：让模型判断问题属于哪个类别，走那个类别的出口。
 * 后端是 app/agent/dsl/nodes/question_classifier.py；默认配置同共用样例 default-configs.json（还没有类别）。
 * 出口是各类别的 id，显示名是类别名（没起名的不带 label）；输出 class_id、class_name。
 */
export const questionClassifierSpec = defineNodeSpec({
  type: 'question_classifier',
  milestone: 'M2.2',
  icon: Guide,
  idPrefix: 'cls',
  kinds: ['chat', 'task'],
  allowInContainer: true,
  supportsErrorPolicy: true,
  defaultConfig: () => ({
    model: {
      model_or_route: null,
      params: { temperature: null, top_p: null, reasoning_effort: null },
    },
    query: '',
    classes: [],
    instruction: '',
    history_turns: 0,
  }),
  outlets: (config) => {
    const classes = config.classes ?? [];
    return handlesOf('question_classifier', config).map((id, index): OutletSpec => {
      const name = classes[index]?.name;
      return name ? { id, label: name } : { id };
    });
  },
  outputs: (config, ctx) => outputsOf('question_classifier', config, ctx.kind),
  card: QuestionClassifierCard,
  panel: QuestionClassifierPanel,
});

registerNode(questionClassifierSpec);
