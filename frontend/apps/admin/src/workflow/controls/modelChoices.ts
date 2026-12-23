import { type ModelCapability, ROUTE_ALIAS_PREFIX } from '@/api/modelHub';
import { modelSupports, routeSupports } from '@/components/model/capability';
import type { TargetCatalog } from '@/components/model/useTargetCatalog';
import type { ModelSelection } from '../dsl/types';

/**
 * 选大模型的选项和能力判断：口径同 ModelTargetSelect（只列启用的、category 为 llm 的，路由在前），
 * 能力规则同后端（components/model/capability.ts）。备用模型的多选、推理强度要不要出现都按它算。
 * 目录用 useTargetCatalog()：智能体编辑器里只有自己有使用权的模型和路由（action=use）。
 */

export type CatalogLists = Pick<TargetCatalog, 'models' | 'routes'>;

export interface TargetChoice {
  value: string;
  label: string;
}

const LLM = 'llm';
const ENABLED = 'enabled';

/**
 * 没选模型时的模型选择，同后端 ModelSelection 什么都不填时的值（共用样例 default-configs.json）：
 * 智能体、大模型、问题分类、参数提取节点的默认配置都从它起。
 */
export function emptyModelSelection(): ModelSelection {
  return {
    model_or_route: null,
    params: { temperature: null, top_p: null, reasoning_effort: null },
  };
}

export function llmRouteChoices(lists: CatalogLists, capability?: ModelCapability): TargetChoice[] {
  return lists.routes
    .filter((route) => route.category === LLM && route.status === ENABLED)
    .filter((route) => !capability || routeSupports(route, capability, lists.models))
    .map((route) => ({ value: route.alias, label: route.alias }));
}

export function llmModelChoices(lists: CatalogLists, capability?: ModelCapability): TargetChoice[] {
  return lists.models
    .filter((model) => model.category === LLM && model.status === ENABLED)
    .filter((model) => !capability || modelSupports(model, capability, lists.models))
    .map((model) => ({ value: model.id, label: `${model.display_name} · ${model.model_name}` }));
}

/** 模型 id 或 @别名有没有这项能力；目录里查不到的（被删、没有使用权）算没有 */
export function targetSupports(
  target: string,
  capability: ModelCapability,
  lists: CatalogLists,
): boolean {
  if (target.startsWith(ROUTE_ALIAS_PREFIX)) {
    const route = lists.routes.find((item) => item.alias === target);
    return route !== undefined && routeSupports(route, capability, lists.models);
  }
  const model = lists.models.find((item) => item.id === target);
  return model !== undefined && modelSupports(model, capability, lists.models);
}

const JSON_CAPABILITIES: readonly ModelCapability[] = ['json_schema', 'json_object'];

/** 能不能出结构化结果：两种 JSON 输出有一种就行（同后端 validation/resources.py 的 JSON_OUTPUT） */
export function targetOutputsJson(target: string, lists: CatalogLists): boolean {
  return JSON_CAPABILITIES.some((capability) => targetSupports(target, capability, lists));
}

/** 能选的（启用、category 对、有要求的能力）里有没有它；没有的标红（没有使用权、停用、删了） */
export function targetSelectable(
  target: string,
  lists: CatalogLists,
  capability?: ModelCapability,
): boolean {
  return [...llmRouteChoices(lists, capability), ...llmModelChoices(lists, capability)].some(
    (choice) => choice.value === target,
  );
}
