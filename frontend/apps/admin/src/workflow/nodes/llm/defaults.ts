import { OUTPUT_TOKENS } from '../../controls/bounds';
import { emptyModelSelection } from '../../controls/modelChoices';
import type { NodeConfigOf } from '../../dsl/types';

/**
 * 大模型节点的默认配置：同共用样例 default-configs.json，模型留空，发布前要选。
 * 新建节点用它；草稿里的节点缺了 config 时面板按它显示（同后端的默认值）。
 */
export function defaultLlmConfig(): NodeConfigOf<'llm'> {
  return {
    model: emptyModelSelection(),
    fallback_models: [],
    system_prompt: '',
    prompt: '',
    context: null,
    history_turns: 0,
    response_format: { kind: 'text' },
    max_output_tokens: OUTPUT_TOKENS.fallback,
  };
}
