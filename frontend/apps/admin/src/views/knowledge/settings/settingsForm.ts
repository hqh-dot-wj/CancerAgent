import type {
  ChunkPolicy,
  KnowledgeBaseOut,
  KnowledgeBaseUpdateIn,
  ParseMode,
  RetrievalDefaults,
} from '@/api/knowledge';
import { descriptionValue, type FigureMode } from '../bases/kbForm';
import {
  CHUNK_FIELDS,
  type ChunkKey,
  chunkOrderValid,
  type NumberField,
  type NumberValues,
  requiredFilled,
  RETRIEVAL_FIELDS,
  type RetrievalKey,
} from './numberFields';

/** 设置页签的表单：字段名同 KnowledgeBaseUpdateIn，数值项清空时为 null */
export interface SettingsForm {
  name: string;
  description: string;
  access_controlled: boolean;
  parse_mode: ParseMode;
  allow_external_parse: boolean;
  ocr_model_or_route: string | null;
  figure_mode: FigureMode;
  figure_model_or_route: string | null;
  /** 输入框清空时回到默认值，不会是 null（后端不收 null） */
  figure_max_per_document: number;
  rerank_model_or_route: string | null;
  /** 查询改写模型；为空时改写不执行 */
  query_model_or_route: string | null;
  /** retrieval_defaults.rewrite_query：开关单独放，数值表单里没有它 */
  rewrite_query: boolean;
  retrieval_defaults: NumberValues<RetrievalKey>;
  chunk_policy: NumberValues<ChunkKey>;
}

/** 不用比较内部结构、相等就是没改的字段；可空的模型清空时提交 null */
const SCALAR_KEYS = [
  'access_controlled',
  'parse_mode',
  'allow_external_parse',
  'ocr_model_or_route',
  'figure_mode',
  'figure_model_or_route',
  'figure_max_per_document',
  'rerank_model_or_route',
  'query_model_or_route',
] as const;

function valuesOf<K extends string>(
  source: Partial<Record<K, number | null>>,
  fields: readonly NumberField<K>[],
): NumberValues<K> {
  const entries = fields.map(
    (field) =>
      [
        field.key,
        source[field.key] === undefined ? (field.defaultValue ?? null) : source[field.key],
      ] as const,
  );
  return Object.fromEntries(entries) as NumberValues<K>;
}

export function settingsFormOf(kb: KnowledgeBaseOut): SettingsForm {
  return {
    name: kb.name,
    description: kb.description ?? '',
    access_controlled: kb.access_controlled,
    parse_mode: kb.parse_mode,
    allow_external_parse: kb.allow_external_parse,
    ocr_model_or_route: kb.ocr_model_or_route,
    figure_mode: kb.figure_mode,
    figure_model_or_route: kb.figure_model_or_route,
    figure_max_per_document: kb.figure_max_per_document,
    rerank_model_or_route: kb.rerank_model_or_route,
    query_model_or_route: kb.query_model_or_route ?? null,
    rewrite_query: kb.retrieval_defaults.rewrite_query ?? false,
    retrieval_defaults: valuesOf(kb.retrieval_defaults, RETRIEVAL_FIELDS),
    chunk_policy: valuesOf(kb.chunk_policy, CHUNK_FIELDS),
  };
}

function sameValues<K extends string>(
  edited: NumberValues<K>,
  saved: NumberValues<K>,
  fields: readonly NumberField<K>[],
): boolean {
  return fields.every((field) => edited[field.key] === saved[field.key]);
}

/** 只含改过的字段；分块策略、检索参数是整体字段，改了其中一项就整份提交 */
export function settingsPatch(form: SettingsForm, kb: KnowledgeBaseOut): KnowledgeBaseUpdateIn {
  const saved = settingsFormOf(kb);
  const patch: KnowledgeBaseUpdateIn = {};
  const name = form.name.trim();
  if (name !== saved.name) {
    patch.name = name;
  }
  const description = descriptionValue(form.description);
  if (description !== descriptionValue(saved.description)) {
    patch.description = description;
  }
  for (const key of SCALAR_KEYS) {
    if (form[key] !== saved[key]) {
      Object.assign(patch, { [key]: form[key] });
    }
  }
  const rewriteChanged = form.rewrite_query !== saved.rewrite_query;
  if (
    rewriteChanged ||
    !sameValues(form.retrieval_defaults, saved.retrieval_defaults, RETRIEVAL_FIELDS)
  ) {
    // 整份提交：表单里没有的项沿用库上的值，不被重置
    patch.retrieval_defaults = {
      ...kb.retrieval_defaults,
      ...form.retrieval_defaults,
      rewrite_query: form.rewrite_query,
    } as RetrievalDefaults;
  }
  if (!sameValues(form.chunk_policy, saved.chunk_policy, CHUNK_FIELDS)) {
    patch.chunk_policy = { ...form.chunk_policy } as ChunkPolicy;
  }
  return patch;
}

/** 开了查询改写却没选改写模型：后端不改写，提交前拦下（knowledge-admin-v2.md 第 5.4 节） */
export function rewriteModelMissing(form: SettingsForm): boolean {
  return form.rewrite_query && !form.query_model_or_route;
}

/** 能提交：名称不空、必填数值都已填、分块次序成立 */
export function settingsComplete(form: SettingsForm): boolean {
  return (
    form.name.trim() !== '' &&
    requiredFilled(form.retrieval_defaults, RETRIEVAL_FIELDS) &&
    requiredFilled(form.chunk_policy, CHUNK_FIELDS) &&
    chunkOrderValid(form.chunk_policy)
  );
}
