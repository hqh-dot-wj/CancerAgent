import type { ChunkPolicy, RetrievalDefaults } from '@/api/knowledge';

/**
 * 设置页签里的数值项：取值范围同 OpenAPI 的 RetrievalDefaults、ChunkPolicy
 * （后端 app/knowledge/schemas/common.py），由 ElInputNumber 的 min、max、step 表达。
 */

/** 检索参数里的数值项；rewrite_query 是开关，不在数值表单里 */
export type RetrievalKey = Exclude<keyof RetrievalDefaults, 'rewrite_query'>;
export type ChunkKey = keyof ChunkPolicy;

/** 编辑中的数值：清空输入框时为 null */
export type NumberValues<K extends string> = Record<K, number | null>;

export interface NumberField<K extends string> {
  key: K;
  min: number;
  max: number;
  step: number;
  /** 小数位数；不填为整数 */
  precision?: number;
  /** 可以留空（表示不限） */
  nullable?: boolean;
  /** 源数据缺省该字段时的回退默认值 */
  defaultValue?: number;
}

export interface NumberRange {
  min: number;
  max: number;
}

const INTEGER = 0;
const TOP_N_MAX = 20;
const CANDIDATES_MIN = 10;
const CANDIDATES_MAX = 200;
const CANDIDATES_STEP = 10;
const RERANK_CANDIDATES_MIN = 5;
const RERANK_CANDIDATES_MAX = 100;
const RERANK_CANDIDATES_STEP = 5;
const RRF_K_MAX = 200;
const WEIGHT_MAX = 5;
const WEIGHT_STEP = 0.1;
const SCORE_STEP = 0.05;
const SCORE_PRECISION = 2;
/** 最大向量距离是开区间 (0, 2]：最小取两位小数里大于 0 的第一个值 */
const DISTANCE_MIN = 0.01;
const TOKEN_BUDGET_MIN = 200;
const TOKEN_BUDGET_MAX = 32000;
const TOKEN_BUDGET_STEP = 100;
const NEIGHBOR_WINDOW_MAX = 3;
const PARAGRAPH_MIN = 200;
const PARAGRAPH_MAX = 8000;
const CHUNK_MIN_MIN = 20;
const CHUNK_MIN_MAX = 2000;
const CHUNK_MIN_STEP = 10;
const CHUNK_MAX_MIN = 100;
const CHUNK_MAX_MAX = 4000;
const CHARS_STEP = 50;
const OVERLAP_MAX = 5;

export const RETRIEVAL_FIELDS: readonly NumberField<RetrievalKey>[] = [
  { key: 'top_n', min: 1, max: TOP_N_MAX, step: 1, precision: INTEGER },
  {
    key: 'candidates_per_route',
    min: CANDIDATES_MIN,
    max: CANDIDATES_MAX,
    step: CANDIDATES_STEP,
    precision: INTEGER,
  },
  {
    key: 'rerank_candidates',
    min: RERANK_CANDIDATES_MIN,
    max: RERANK_CANDIDATES_MAX,
    step: RERANK_CANDIDATES_STEP,
    precision: INTEGER,
  },
  { key: 'rrf_k', min: 1, max: RRF_K_MAX, step: 1, precision: INTEGER },
  { key: 'vector_weight', min: 0, max: WEIGHT_MAX, step: WEIGHT_STEP, precision: 1 },
  { key: 'keyword_weight', min: 0, max: WEIGHT_MAX, step: WEIGHT_STEP, precision: 1 },
  {
    key: 'rerank_threshold',
    min: 0,
    max: 1,
    step: SCORE_STEP,
    precision: SCORE_PRECISION,
    nullable: true,
  },
  {
    key: 'max_vector_distance',
    min: DISTANCE_MIN,
    max: 2,
    step: SCORE_STEP,
    precision: SCORE_PRECISION,
    nullable: true,
  },
  {
    key: 'token_budget',
    min: TOKEN_BUDGET_MIN,
    max: TOKEN_BUDGET_MAX,
    step: TOKEN_BUDGET_STEP,
    precision: INTEGER,
  },
  {
    key: 'neighbor_window',
    min: 0,
    max: NEIGHBOR_WINDOW_MAX,
    step: 1,
    precision: INTEGER,
    defaultValue: 0,
  },
];

export const CHUNK_FIELDS: readonly NumberField<ChunkKey>[] = [
  {
    key: 'paragraph_max_chars',
    min: PARAGRAPH_MIN,
    max: PARAGRAPH_MAX,
    step: CHARS_STEP,
    precision: INTEGER,
  },
  {
    key: 'chunk_min_chars',
    min: CHUNK_MIN_MIN,
    max: CHUNK_MIN_MAX,
    step: CHUNK_MIN_STEP,
    precision: INTEGER,
  },
  {
    key: 'chunk_max_chars',
    min: CHUNK_MAX_MIN,
    max: CHUNK_MAX_MAX,
    step: CHARS_STEP,
    precision: INTEGER,
  },
  { key: 'overlap_sentences', min: 0, max: OVERLAP_MAX, step: 1, precision: INTEGER },
];

/** 分块策略的次序约束 chunk_min < chunk_max ≤ paragraph_max：一项的范围随另一项的当前值收紧 */
interface Relation {
  key: ChunkKey;
  other: ChunkKey;
  bound: keyof NumberRange;
  offset: number;
}

const CHUNK_RELATIONS: readonly Relation[] = [
  { key: 'chunk_min_chars', other: 'chunk_max_chars', bound: 'max', offset: -1 },
  { key: 'chunk_max_chars', other: 'chunk_min_chars', bound: 'min', offset: 1 },
  { key: 'chunk_max_chars', other: 'paragraph_max_chars', bound: 'max', offset: 0 },
  { key: 'paragraph_max_chars', other: 'chunk_max_chars', bound: 'min', offset: 0 },
];

/** 不随其他项变化的范围 */
export function staticRange<K extends string>(_values: NumberValues<K>, field: NumberField<K>) {
  return { min: field.min, max: field.max };
}

/** 分块策略某一项当前允许的范围；另一项清空时不收紧。max 不会小于 min（ElInputNumber 会报错） */
export function chunkRange(values: NumberValues<ChunkKey>, field: NumberField<ChunkKey>) {
  const range: NumberRange = { min: field.min, max: field.max };
  for (const relation of CHUNK_RELATIONS) {
    const other = values[relation.other];
    if (relation.key !== field.key || other === null) {
      continue;
    }
    const limit = other + relation.offset;
    range[relation.bound] =
      relation.bound === 'min' ? Math.max(range.min, limit) : Math.min(range.max, limit);
  }
  return { min: range.min, max: Math.max(range.min, range.max) };
}

/** 次序约束是否满足（各项都已填） */
export function chunkOrderValid(values: NumberValues<ChunkKey>): boolean {
  const { chunk_min_chars: low, chunk_max_chars: high, paragraph_max_chars: paragraph } = values;
  return low !== null && high !== null && paragraph !== null && low < high && high <= paragraph;
}

/** 必填的数值项都已填 */
export function requiredFilled<K extends string>(
  values: NumberValues<K>,
  fields: readonly NumberField<K>[],
): boolean {
  return fields.every((field) => field.nullable === true || values[field.key] !== null);
}
