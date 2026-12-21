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
  | 'neighbor_window';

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
const TAG_SEPARATORS = /[,，、]+/u;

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
];

/** 面板的取值：数值项 null 表示用默认值 */
export type RetrievalOverrides = Record<NumberParam, number | null> & {
  rerank: boolean;
  rerank_model_or_route: string | null;
  tags_text: string;
  include_expired: boolean;
  rewrite_query: boolean;
  query_model_or_route: string | null;
};

export function emptyOverrides(): RetrievalOverrides {
  const numbers = Object.fromEntries(PARAM_SPECS.map((spec) => [spec.key, null]));
  return {
    ...(numbers as Record<NumberParam, null>),
    rerank: true,
    rerank_model_or_route: null,
    tags_text: '',
    include_expired: false,
    rewrite_query: false,
    query_model_or_route: null,
  };
}

export function splitFilterTags(raw: string): string[] {
  return [
    ...new Set(
      raw
        .split(TAG_SEPARATORS)
        .map((item) => item.trim())
        .filter(Boolean),
    ),
  ];
}

function applyExtraOptions(options: RetrievalOptions, overrides: RetrievalOverrides): boolean {
  let changed = false;
  const tags = splitFilterTags(overrides.tags_text);
  if (tags.length > 0) {
    options.tags = tags;
    changed = true;
  }
  if (overrides.include_expired) {
    options.include_expired = true;
    changed = true;
  }
  if (overrides.rewrite_query) {
    options.rewrite_query = true;
    if (overrides.query_model_or_route) {
      options.query_model_or_route = overrides.query_model_or_route;
    }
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
