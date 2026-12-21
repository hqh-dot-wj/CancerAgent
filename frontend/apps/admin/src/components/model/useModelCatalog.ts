import { useCan } from '@agent-platform/auth';
import { inject, type InjectionKey, provide, shallowReactive } from 'vue';
import {
  type EmbeddingSpaceOut,
  listEmbeddingSpaces,
  listModels,
  listRoutes,
  type ModelOut,
  type ModelRouteOut,
  ROUTE_ALIAS_PREFIX,
} from '@/api/modelHub';
import { useLatestLoad } from '@/composables/useLatestLoad';

/**
 * 模型目录：模型、路由、向量空间三份列表，选模型的下拉和表格里的名称都从这里取。
 * 不要解构，直接用 catalog.models、catalog.loading。
 */
export interface ModelCatalog {
  /** 当前登录人有 model.read；没有时不请求，列表都为空 */
  readonly available: boolean;
  readonly loading: boolean;
  readonly failed: boolean;
  readonly models: readonly ModelOut[];
  readonly routes: readonly ModelRouteOut[];
  readonly spaces: readonly EmbeddingSpaceOut[];
  /** 新建模型、路由、空间之后重新拉 */
  reload(): Promise<void>;
  /** 模型 id 或 @别名 → 显示名；查不到（被删、没权限）时原样返回，空值返回空串 */
  targetLabel(target: string | null | undefined): string;
  /** 空间 id → 名称；查不到时返回 #id */
  spaceLabel(spaceId: number | null | undefined): string;
}

const CATALOG_KEY: InjectionKey<ModelCatalog> = Symbol('admin:model-catalog');

interface CatalogLists {
  models: ModelOut[];
  routes: ModelRouteOut[];
  spaces: EmbeddingSpaceOut[];
}

async function loadLists(signal: AbortSignal): Promise<CatalogLists> {
  const [models, routes, spaces] = await Promise.all([
    listModels(undefined, signal),
    listRoutes(signal),
    listEmbeddingSpaces(signal),
  ]);
  return { models, routes, spaces };
}

function createCatalog(): ModelCatalog {
  const { has } = useCan();
  const load = useLatestLoad();
  const lists = shallowReactive<CatalogLists>({ models: [], routes: [], spaces: [] });

  async function reload(): Promise<void> {
    if (!has('model.read')) {
      return;
    }
    await load.run(loadLists, (next) => Object.assign(lists, next));
  }

  function targetLabel(target: string | null | undefined): string {
    if (!target) {
      return '';
    }
    if (target.startsWith(ROUTE_ALIAS_PREFIX)) {
      return target;
    }
    const model = lists.models.find((item) => item.id === target);
    return model ? model.display_name : target;
  }

  function spaceLabel(spaceId: number | null | undefined): string {
    if (spaceId === null || spaceId === undefined) {
      return '';
    }
    return lists.spaces.find((item) => item.id === spaceId)?.name ?? `#${spaceId}`;
  }

  void reload();
  return {
    get available() {
      return has('model.read');
    },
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
    get spaces() {
      return lists.spaces;
    },
    reload,
    targetLabel,
    spaceLabel,
  };
}

/** 页面级调用一次：加载目录并提供给子组件，同一页面里的下拉共用一份 */
export function provideModelCatalog(): ModelCatalog {
  const catalog = createCatalog();
  provide(CATALOG_KEY, catalog);
  return catalog;
}

/** 取页面提供的目录；没有提供者时（单独使用、测试）自己加载一份 */
export function useModelCatalog(): ModelCatalog {
  return inject(CATALOG_KEY, null) ?? createCatalog();
}
