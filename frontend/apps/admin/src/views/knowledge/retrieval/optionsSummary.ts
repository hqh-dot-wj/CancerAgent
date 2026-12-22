import { useI18n } from 'vue-i18n';
import type { RetrievalDefaults } from '@/api/knowledge';
import type { RetrievalOptions, RetrievalTraceOut } from '@/api/knowledgeRetrieval';
import { useModelCatalog } from '@/components/model';
import { defaultValue, type NumberParam, PARAM_SPECS } from './retrievalOptions';

/**
 * 检索参数的摘要：执行详情里「和库默认不同的生效参数」、评测作业的「自定义参数」都用它列出。
 * 每项的名字是 kbRetrieval.params.<key>；value 为 null 表示不限。
 */

type TraceOptions = RetrievalTraceOut['options'];

export type OptionValue = number | boolean | string | readonly string[] | null;

export interface OptionEntry {
  key: string;
  value: OptionValue;
  /** 值是模型 id 或 @别名，显示时换成模型名 */
  model?: boolean;
}

function numberEntries(
  options: Partial<Record<string, unknown>>,
  rerank: boolean,
  keep: (key: NumberParam, value: number | null) => boolean,
): OptionEntry[] {
  return PARAM_SPECS.flatMap((spec) => {
    if (spec.rerankOnly && !rerank) {
      return [];
    }
    const raw = options[spec.key];
    const value = typeof raw === 'number' ? raw : null;
    return keep(spec.key, value) ? [{ key: spec.key, value }] : [];
  });
}

function filterEntries(options: { tags?: string[] | null; include_expired?: boolean | null }) {
  const entries: OptionEntry[] = [];
  if (options.tags && options.tags.length > 0) {
    entries.push({ key: 'tags', value: options.tags });
  }
  if (options.include_expired) {
    entries.push({ key: 'include_expired', value: true });
  }
  return entries;
}

/** 这次检索实际生效的参数里，和知识库默认参数不同的项（重排默认开） */
export function changedFromDefaults(
  options: TraceOptions,
  defaults: RetrievalDefaults,
): OptionEntry[] {
  const rerank = options.rerank !== false;
  const entries: OptionEntry[] = rerank ? [] : [{ key: 'rerank', value: false }];
  entries.push(
    ...numberEntries(options, rerank, (key, value) => value !== defaultValue(defaults, key)),
  );
  const rewrite = options.rewrite_query ?? false;
  if (rewrite !== (defaults.rewrite_query ?? false)) {
    entries.push({ key: 'rewrite_query', value: rewrite });
  }
  return [...entries, ...filterEntries(options)];
}

/** 评测作业带的自定义参数：只列填了的项；没有自定义参数时为空 */
export function requestedOptions(options: RetrievalOptions | null | undefined): OptionEntry[] {
  if (!options) {
    return [];
  }
  const rerank = options.rerank !== false;
  const entries: OptionEntry[] = rerank ? [] : [{ key: 'rerank', value: false }];
  if (rerank && options.rerank_model_or_route) {
    entries.push({
      key: 'rerank_model_or_route',
      value: options.rerank_model_or_route,
      model: true,
    });
  }
  entries.push(...numberEntries(options, rerank, (_, value) => value !== null));
  if (options.rewrite_query !== null && options.rewrite_query !== undefined) {
    entries.push({ key: 'rewrite_query', value: options.rewrite_query });
  }
  if (options.rewrite_query !== false && options.query_model_or_route) {
    entries.push({ key: 'query_model_or_route', value: options.query_model_or_route, model: true });
  }
  return [...entries, ...filterEntries(options)];
}

export interface OptionText {
  key: string;
  label: string;
  text: string;
}

/** 把参数摘要换成「名字 值」：开关写「开」「关」，模型写模型名，标签用顿号连起来 */
export function useOptionText() {
  const { t } = useI18n();
  const catalog = useModelCatalog();

  function valueText(entry: OptionEntry): string {
    const { value } = entry;
    if (value === null) {
      return t('kbRetrieval.params.unlimited');
    }
    if (typeof value === 'boolean') {
      return t(value ? 'kbRetrieval.params.on' : 'kbRetrieval.params.off');
    }
    if (Array.isArray(value)) {
      return value.join(t('kbRetrieval.params.tagSeparator'));
    }
    return entry.model ? catalog.targetLabel(String(value)) : String(value);
  }

  return (entries: readonly OptionEntry[]): OptionText[] =>
    entries.map((entry) => ({
      key: entry.key,
      label: t(`kbRetrieval.params.${entry.key}`),
      text: valueText(entry),
    }));
}
