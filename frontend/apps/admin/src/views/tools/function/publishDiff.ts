import type { FunctionVersionOut } from '@/api/toolFunctions';
import { i18n } from '@/plugins/i18n';
import { collapse, type DiffLine, lineDiff, stableJson } from '../detail/operationDiff';
import { DRAFT_FIELDS, type DraftField } from './functionForm';

/**
 * 发布弹窗里草稿和当前版本的对比（executor-v1.md 10.2、11.3）：按字段逐行比较，schema 按键排序后的 JSON 比，
 * 允许的域名一行一个，内存、副作用比文字。只列有变化的字段，没变的行只留改动前后几行。
 * 还没发布过时和空的比，全是新增行。纯函数；OperationDiff.vue 按行渲染。
 */

/** 草稿和版本共有的内容 */
export type FunctionContent = Pick<FunctionVersionOut, DraftField>;

export interface FieldDiff {
  field: DraftField;
  lines: DiffLine[];
}

const TEXT_OF: Readonly<Record<DraftField, (content: FunctionContent) => string>> = {
  operation: (content) => content.operation,
  description: (content) => content.description,
  source: (content) => content.source,
  input_schema: (content) => stableJson(content.input_schema),
  output_schema: (content) => (content.output_schema ? stableJson(content.output_schema) : ''),
  config_schema: (content) => stableJson(content.config_schema),
  allowed_domains: (content) => content.allowed_domains.join('\n'),
  memory_mb: (content) => i18n.global.t('tools.function.memory', { n: content.memory_mb }),
  side_effect: (content) =>
    i18n.global.t(
      content.side_effect
        ? 'tools.function.publish.sideEffectOn'
        : 'tools.function.publish.sideEffectOff',
    ),
};

export function publishDiff(draft: FunctionContent, current: FunctionContent | null): FieldDiff[] {
  return DRAFT_FIELDS.flatMap((field) => {
    const before = current ? TEXT_OF[field](current) : '';
    const after = TEXT_OF[field](draft);
    return before === after ? [] : [{ field, lines: collapse(lineDiff(before, after)) }];
  });
}

/** 副作用从「有」改成「没有」：发布后调用前不再询问用户 */
export function sideEffectDropped(
  draft: FunctionContent,
  current: FunctionContent | null,
): boolean {
  return current !== null && current.side_effect && !draft.side_effect;
}
