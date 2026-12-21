import type { RetrievalDefaults } from '@/api/knowledge';
import type { RetrievalOptions } from '@/api/knowledgeRetrieval';

/**
 * 命中测试的「参数」面板：每项为空时用知识库的 retrieval_defaults，只把填了的项发给后端。
 * 取值范围同 OpenAPI 的 RetrievalOptions（后端 app/knowledge/schemas/common.py），改了要同步。
 */

/** 面板里的数值项，顺序即显示顺序 */
export type NumberParam =
  | 'top_n'
  | 'vector_weight'
  | 'keyword_weight'
  | 'rrf_k'
  | 'candidates_per_route'
  | 'rerank_candidates'
  | 'rerank_threshold'
  | 'max_vector_distance';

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
/** 最大向量距离要大于 0（exclusiveMinimum），控件上取最小的两位小数 */
const DISTANCE_MIN = 0.01;
const DISTANCE_MAX = 2;
const DECIMALS = 2;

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
];

/** 面板的取值：数值项 null 表示用默认值 */
export type RetrievalOverrides = Record<NumberParam, number | null> & {
  rerank: boolean;
  rerank_model_or_route: string | null;
};

export function emptyOverrides(): RetrievalOverrides {
  const numbers = Object.fromEntries(PARAM_SPECS.map((spec) => [spec.key, null]));
  return { ...(numbers as Record<NumberParam, null>), rerank: true, rerank_model_or_route: null };
}

/**
 * 只带填了的项；一项都没改时返回 null（整份用知识库默认值）。
 * rerank 在 RetrievalOptions 里必填，带上时就是面板上的开关值；关掉重排后，重排相关的项不再发送。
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
  return changed ? options : null;
}

/** 占位文字：知识库默认值；默认值为空（不限）时返回 null */
export function defaultValue(defaults: RetrievalDefaults, key: NumberParam): number | null {
  return defaults[key] ?? null;
}
