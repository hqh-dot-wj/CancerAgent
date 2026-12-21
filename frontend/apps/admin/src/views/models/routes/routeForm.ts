import {
  type DataResidency,
  type ModelCategory,
  type ModelOut,
  type ModelRouteCreateIn,
  ROUTE_ALIAS_PREFIX,
} from '@/api/modelHub';

/**
 * 路由的别名规则、按类别选模型、备用模型排序与请求体（纯函数）。
 * 别名与后端 ModelRouteCreateIn.alias 一致：pattern ^@[a-z0-9][a-z0-9._/-]*$，连 @ 最多 128 个字符。
 */

/** 输入框只填 @ 后面的部分 */
export const ALIAS_BODY_MAX_LENGTH = 127;
const ALIAS_DISALLOWED = /[^a-z0-9._/-]/g;
const ALIAS_START = /^[a-z0-9]/;
const DEFAULT_RESIDENCY: DataResidency = 'domestic';
const ENABLED = 'enabled';

/** 输入时把大写转成小写，去掉其余不允许的字符（空格、中文、其他符号） */
export function sanitizeAliasBody(value: string): string {
  return value.toLowerCase().replace(ALIAS_DISALLOWED, '');
}

/** 别名的问题：start 表示不是以小写字母或数字开头；没问题时为空串 */
export function aliasIssue(body: string): 'start' | '' {
  return body === '' || ALIAS_START.test(body) ? '' : 'start';
}

export function fullAlias(body: string): string {
  return `${ROUTE_ALIAS_PREFIX}${body}`;
}

export interface RouteForm {
  aliasBody: string;
  category: ModelCategory | '';
  primaryModelId: string;
  /** 主模型失败时按顺序换 */
  fallbackIds: string[];
  residency: DataResidency;
}

export function routeFormOf(): RouteForm {
  return {
    aliasBody: '',
    category: '',
    primaryModelId: '',
    fallbackIds: [],
    residency: DEFAULT_RESIDENCY,
  };
}

/** 主模型、备用模型的候选：所选类别里启用的模型 */
export function routeModelChoices(
  models: readonly ModelOut[],
  category: ModelCategory | '',
): ModelOut[] {
  if (category === '') {
    return [];
  }
  return models.filter((model) => model.category === category && model.status === ENABLED);
}

/** 换类别：已选的主模型、备用模型不属于新类别，一并清掉 */
export function withCategory(form: RouteForm, category: ModelCategory): RouteForm {
  if (form.category === category) {
    return form;
  }
  return { ...form, category, primaryModelId: '', fallbackIds: [] };
}

/** 换主模型：它不能同时是备用模型 */
export function withPrimary(form: RouteForm, modelId: string): RouteForm {
  return {
    ...form,
    primaryModelId: modelId,
    fallbackIds: form.fallbackIds.filter((id) => id !== modelId),
  };
}

/** 把 from 位置的一项挪到 to 位置；越界时原样返回一份拷贝 */
export function moveItem<T>(items: readonly T[], from: number, to: number): T[] {
  const next = [...items];
  if (from < 0 || from >= next.length || to < 0 || to >= next.length || from === to) {
    return next;
  }
  const [moved] = next.splice(from, 1);
  next.splice(to, 0, moved as T);
  return next;
}

export function routeFormReady(form: RouteForm): boolean {
  return (
    form.aliasBody !== '' &&
    aliasIssue(form.aliasBody) === '' &&
    form.category !== '' &&
    form.primaryModelId !== ''
  );
}

export function routeCreateInput(form: RouteForm): ModelRouteCreateIn {
  return {
    alias: fullAlias(form.aliasBody),
    category: form.category || 'llm',
    primary_model_id: form.primaryModelId,
    fallback_model_ids: form.fallbackIds.filter((id) => id !== form.primaryModelId),
    max_data_residency: form.residency,
  };
}
