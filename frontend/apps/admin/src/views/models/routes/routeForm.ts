import {
  type DataResidency,
  type ModelCategory,
  type ModelOut,
  type ModelRouteCreateIn,
  type ModelRouteOut,
  ROUTE_ALIAS_PREFIX,
  type RouteUpdateIn,
} from '@/api/modelHub';
import { changedFields } from '../shared/patch';

/**
 * 路由的别名规则、按类别选模型、备用模型排序与请求体（纯函数）。
 * 别名与后端 ModelRouteCreateIn.alias 一致：pattern ^@[a-z0-9][a-z0-9._/-]*$，连 @ 最多 128 个字符。
 */

/** 输入框只填 @ 后面的部分 */
export const ALIAS_BODY_MAX_LENGTH = 127;
export const DESCRIPTION_MAX_LENGTH = 256;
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
  /** 经济模型：预算吃紧时降级用，可不填 */
  economyModelId: string;
  /** 主模型失败时按顺序换 */
  fallbackIds: string[];
  residency: DataResidency;
  description: string;
}

export function routeFormOf(): RouteForm {
  return {
    aliasBody: '',
    category: '',
    primaryModelId: '',
    economyModelId: '',
    fallbackIds: [],
    residency: DEFAULT_RESIDENCY,
    description: '',
  };
}

/**
 * 主模型、备用模型的候选：所选类别里启用的模型。编辑时 keep 是路由现在用着的模型，
 * 已停用的也列出来，下拉和备用列表才能显示名称（主模型不能换成停用的，后端会拒绝）。
 */
export function routeModelChoices(
  models: readonly ModelOut[],
  category: ModelCategory | '',
  keep: readonly string[] = [],
): ModelOut[] {
  if (category === '') {
    return [];
  }
  return models.filter(
    (model) => model.category === category && (model.status === ENABLED || keep.includes(model.id)),
  );
}

/** 换类别：已选的主模型、经济模型、备用模型不属于新类别，一并清掉 */
export function withCategory(form: RouteForm, category: ModelCategory): RouteForm {
  if (form.category === category) {
    return form;
  }
  return { ...form, category, primaryModelId: '', economyModelId: '', fallbackIds: [] };
}

/** 换主模型：它不能同时是经济模型或备用模型 */
export function withPrimary(form: RouteForm, modelId: string): RouteForm {
  return {
    ...form,
    primaryModelId: modelId,
    economyModelId: form.economyModelId === modelId ? '' : form.economyModelId,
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

/** 经济模型、描述没填时不带 */
export function routeCreateInput(form: RouteForm): ModelRouteCreateIn {
  const body: ModelRouteCreateIn = {
    alias: fullAlias(form.aliasBody),
    category: form.category || 'llm',
    primary_model_id: form.primaryModelId,
    fallback_model_ids: form.fallbackIds.filter((id) => id !== form.primaryModelId),
    max_data_residency: form.residency,
  };
  if (form.economyModelId && form.economyModelId !== form.primaryModelId) {
    body.economy_model_id = form.economyModelId;
  }
  const description = form.description.trim();
  if (description) {
    body.description = description;
  }
  return body;
}

/** 编辑路由：别名、类别不能改，只读展示 */
export function routeFormFrom(route: ModelRouteOut): RouteForm {
  return {
    aliasBody: route.alias.startsWith(ROUTE_ALIAS_PREFIX)
      ? route.alias.slice(ROUTE_ALIAS_PREFIX.length)
      : route.alias,
    category: route.category,
    primaryModelId: route.primary_model_id,
    economyModelId: route.economy_model_id ?? '',
    fallbackIds: [...route.fallback_model_ids],
    residency: route.max_data_residency,
    description: route.description ?? '',
  };
}

/** 完整的修改请求体；经济模型、描述清空时传 null */
function routeUpdateBody(form: RouteForm): RouteUpdateIn {
  const economy = form.economyModelId !== form.primaryModelId ? form.economyModelId : '';
  return {
    primary_model_id: form.primaryModelId || undefined,
    economy_model_id: economy || null,
    fallback_model_ids: form.fallbackIds.filter((id) => id !== form.primaryModelId),
    max_data_residency: form.residency,
    description: form.description.trim() || null,
  };
}

/** 只提交改过的字段 */
export function routeChanges(route: ModelRouteOut, form: RouteForm): RouteUpdateIn {
  return changedFields(routeUpdateBody(routeFormFrom(route)), routeUpdateBody(form));
}
