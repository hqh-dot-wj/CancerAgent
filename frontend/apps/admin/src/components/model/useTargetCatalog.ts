import { inject, type InjectionKey, provide, shallowReactive } from 'vue';
import {
  listUsableModels,
  listUsableRoutes,
  ROUTE_ALIAS_PREFIX,
  type UsableModelOut,
  type UsableRouteOut,
} from '@/api/modelHub';
import { useLatestLoad } from '@/composables/useLatestLoad';
import type { CapabilityModel, CapabilityRoute } from './capability';
import { useModelCatalog } from './useModelCatalog';

/** 选模型的下拉和名称显示用到的字段，完整列表和使用权列表都有 */
export type TargetModel = CapabilityModel & Pick<UsableModelOut, 'display_name' | 'model_name'>;
export type TargetRoute = CapabilityRoute & Pick<UsableRouteOut, 'alias' | 'status'>;

/**
 * 选「模型或路由」用的目录。不要解构，直接用 catalog.models、catalog.loading。
 *
 * - 模型中心、知识库页面用 provideModelCatalog() 的完整列表（要 model.read）；
 * - 智能体编辑器用 provideTargetCatalog()：只列当前登录人有「使用」授权的（action=use，只要登录）。
 */
export interface TargetCatalog {
  readonly loading: boolean;
  readonly failed: boolean;
  readonly models: readonly TargetModel[];
  readonly routes: readonly TargetRoute[];
  reload(): Promise<void>;
  /** 模型 id 或 @别名 → 显示名；查不到（被删、没有使用权）时原样返回，空值返回空串 */
  targetLabel(target: string | null | undefined): string;
}

const TARGET_KEY: InjectionKey<TargetCatalog> = Symbol('admin:model-targets');

interface UsableLists {
  models: UsableModelOut[];
  routes: UsableRouteOut[];
}

async function loadUsable(signal: AbortSignal): Promise<UsableLists> {
  const [models, routes] = await Promise.all([listUsableModels(signal), listUsableRoutes(signal)]);
  return { models, routes };
}

function createUsableCatalog(): TargetCatalog {
  const load = useLatestLoad();
  const lists = shallowReactive<UsableLists>({ models: [], routes: [] });

  async function reload(): Promise<void> {
    await load.run(loadUsable, (next) => Object.assign(lists, next));
  }

  function targetLabel(target: string | null | undefined): string {
    if (!target) {
      return '';
    }
    if (target.startsWith(ROUTE_ALIAS_PREFIX)) {
      return target;
    }
    return lists.models.find((item) => item.id === target)?.display_name ?? target;
  }

  void reload();
  return {
    get loading() {
      return load.loading;
    },
    get failed() {
      return load.failed;
    },
    get models() {
      return lists.models;
    },
    get routes() {
      return lists.routes;
    },
    reload,
    targetLabel,
  };
}

/** 页面级调用一次：按使用权加载模型和路由，提供给子组件里的 ModelTargetSelect */
export function provideTargetCatalog(): TargetCatalog {
  const catalog = createUsableCatalog();
  provide(TARGET_KEY, catalog);
  return catalog;
}

/** 取页面提供的使用权目录；没有时退回完整的模型目录（useModelCatalog） */
export function useTargetCatalog(): TargetCatalog {
  return inject(TARGET_KEY, null) ?? useModelCatalog();
}
