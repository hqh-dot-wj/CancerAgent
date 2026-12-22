import type { RetrievalDefaults } from '@/api/knowledge';
import type { RetrievalOptions } from '@/api/knowledgeRetrieval';

/**
 * 命中测试的「参数」面板：每项为空时用知识库的 retrieval_defaults，只把填了的项发给后端。
 * 取值范围同 OpenAPI 的 RetrievalOptions（后端 app/knowledge/schemas/common.py）。
 */

export type NumberParam =
  | 'top_n'
  | 'vector_weight'
  | 'keyword_weight'
  | 'rrf_k'
  | 'candidates_per_route'
  | 'rerank_candidates'
  | 'rerank_threshold'
  | 'max_vector_distance'
  | 'neighbor_window'
  | 'token_budget';

export interface ParamSpec {
  key: NumberParam;
  min: number;
  max: number;
  step: number;
  /** 小数位数；整数为 0 */
  precision: number;
  /** 只在开启重排时生效 */
  rerankOnly: boolean;
}

const TOP_N_MAX = 20;
const WEIGHT_MAX = 5;
const WEIGHT_STEP = 0.1;
const RRF_K_MAX = 200;
const CANDIDATES_MIN = 10;
const CANDIDATES_MAX = 200;
const RERANK_CANDIDATES_MIN = 5;
const RERANK_CANDIDATES_MAX = 100;
const FRACTION_STEP = 0.05;
const DISTANCE_MIN = 0.01;
const DISTANCE_MAX = 2;
const DECIMALS = 2;
const NEIGHBOR_WINDOW_MAX = 3;
const TOKEN_BUDGET_MIN = 200;
const TOKEN_BUDGET_MAX = 32000;
const TOKEN_BUDGET_STEP = 100;

/** 标签过滤最多几个：RetrievalOptions.tags 的 maxItems */
export const RETRIEVAL_TAGS_MAX = 20;

function integer(key: NumberParam, min: number, max: number, rerankOnly = false): ParamSpec {
  return { key, min, max, step: 1, precision: 0, rerankOnly };
}

function decimal(key: NumberParam, range: readonly [number, number], step: number): ParamSpec {
  const [min, max] = range;
  return { key, min, max, step, precision: DECIMALS, rerankOnly: key === 'rerank_threshold' };
}

export const PARAM_SPECS: readonly ParamSpec[] = [
  integer('top_n', 1, TOP_N_MAX),
  decimal('vector_weight', [0, WEIGHT_MAX], WEIGHT_STEP),
  decimal('keyword_weight', [0, WEIGHT_MAX], WEIGHT_STEP),
  integer('rrf_k', 1, RRF_K_MAX),
  integer('candidates_per_route', CANDIDATES_MIN, CANDIDATES_MAX),
  integer('rerank_candidates', RERANK_CANDIDATES_MIN, RERANK_CANDIDATES_MAX, true),
  decimal('rerank_threshold', [0, 1], FRACTION_STEP),
  decimal('max_vector_distance', [DISTANCE_MIN, DISTANCE_MAX], FRACTION_STEP),
  integer('neighbor_window', 0, NEIGHBOR_WINDOW_MAX),
  {
    key: 'token_budget',
    min: TOKEN_BUDGET_MIN,
    max: TOKEN_BUDGET_MAX,
    step: TOKEN_BUDGET_STEP,
    precision: 0,
    rerankOnly: false,
  },
];

/** 面板的取值：数值项、改写开关为 null 表示用知识库默认值 */
export type RetrievalOverrides = Record<NumberParam, number | null> & {
  rerank: boolean;
  rerank_model_or_route: string | null;
  tags: string[];
  include_expired: boolean;
  rewrite_query: boolean | null;
  query_model_or_route: string | null;
};

export function emptyOverrides(): RetrievalOverrides {
  const numbers = Object.fromEntries(PARAM_SPECS.map((spec) => [spec.key, null]));
  return {
    ...(numbers as Record<NumberParam, null>),
    rerank: true,
    rerank_model_or_route: null,
    tags: [],
    include_expired: false,
    rewrite_query: null,
    query_model_or_route: null,
  };
}

function applyExtraOptions(options: RetrievalOptions, overrides: RetrievalOverrides): boolean {
  let changed = false;
  if (overrides.tags.length > 0) {
    options.tags = [...overrides.tags];
    changed = true;
  }
  if (overrides.include_expired) {
    options.include_expired = true;
    changed = true;
  }
  if (overrides.rewrite_query !== null) {
    options.rewrite_query = overrides.rewrite_query;
    changed = true;
  }
  // 改写模型只在改写可能执行时带上：开关为 null 时跟库默认，库上开着就用得上
  if (overrides.rewrite_query !== false && overrides.query_model_or_route) {
    options.query_model_or_route = overrides.query_model_or_route;
    changed = true;
  }
  return changed;
}

/**
 * 只带填了的项；一项都没改时返回 null（整份用知识库默认值）。
 */
export function buildOptions(overrides: RetrievalOverrides): RetrievalOptions | null {
  const options: RetrievalOptions = { rerank: overrides.rerank };
  let changed = !overrides.rerank;
  for (const spec of PARAM_SPECS) {
    const value = overrides[spec.key];
    if (value === null || value === undefined || (spec.rerankOnly && !overrides.rerank)) {
      continue;
    }
    options[spec.key] = value;
    changed = true;
  }
  if (overrides.rerank && overrides.rerank_model_or_route) {
    options.rerank_model_or_route = overrides.rerank_model_or_route;
    changed = true;
  }
  if (applyExtraOptions(options, overrides)) {
    changed = true;
  }
  return changed ? options : null;
}

/** 把当前覆盖的数值参数合并回知识库默认检索参数，供逆向诊断台一键固化 */
export function mergeIntoDefaults(
  defaults: RetrievalDefaults,
  overrides: RetrievalOverrides,
): RetrievalDefaults {
  const merged: RetrievalDefaults = {
    ...defaults,
    neighbor_window: defaults.neighbor_window ?? 0,
  };
  for (const spec of PARAM_SPECS) {
    const val = overrides[spec.key];
    if (val !== null && val !== undefined) {
      merged[spec.key] = val;
    }
  }
  return merged;
}

/** 占位文字：知识库默认值；默认值为空（不限）时返回 null */
export function defaultValue(defaults: RetrievalDefaults, key: NumberParam): number | null {
  if (key === 'neighbor_window') {
    return defaults.neighbor_window ?? 0;
  }
  return defaults[key] ?? null;
}

/** 改写开关的显示值：没改过时跟知识库默认 */
export function rewriteOn(overrides: RetrievalOverrides, defaults: RetrievalDefaults): boolean {
  return overrides.rewrite_query ?? defaults.rewrite_query ?? false;
}
