import {
  computed,
  type ComputedRef,
  inject,
  type InjectionKey,
  type MaybeRefOrGetter,
  provide,
  type Ref,
  shallowRef,
  toValue,
} from 'vue';
import { showProblem } from '@/api/problem';
import {
  type HttpCredentialOut,
  listHttpCredentials,
  listToolBindings,
  type ToolBindingOut,
} from '@/api/toolBindings';
import { type LatestLoad, useLatestLoad } from '@/composables/useLatestLoad';

/**
 * 一个智能体的工具绑定和 HTTP 凭据（admin-agent-v1.md 第 4.4 节「工具绑定」「HTTP 凭据」）：
 * 详情页 provideAgentTools 一次，简单表单的「工具」、画布上智能体节点的「工具」、工具节点的卡片和面板、
 * HTTP 请求节点的「认证」共用同一份列表，不各自请求。
 * - 列表在第一次用到时才拉（ensure），之后只在增删改后就地更新（put、drop）或显式 reload；
 * - 没有 provide 时 useAgentTools 返回 null：版本查看等只读场景、单独挂载的表单不显示「工具」一组，
 *   工具节点的卡片只显示操作名。
 */

export interface AgentToolsAccess {
  /** 能看这个智能体：没有时不拉列表 */
  canView?: MaybeRefOrGetter<boolean>;
  /** 能改这个智能体：增删改绑定和凭据 */
  canEdit?: MaybeRefOrGetter<boolean>;
}

/** 一份按 id 增删改的列表 */
export interface ToolCollection<T extends { id: string }> {
  readonly items: Readonly<Ref<readonly T[]>>;
  readonly load: LatestLoad;
  /** 成功拉过一次 */
  readonly ready: Readonly<Ref<boolean>>;
  /** 还没拉过时拉一次；拉过（含失败）不再重拉 */
  ensure(): void;
  reload(): Promise<void>;
  byId(id: string | null | undefined): T | undefined;
  /** 新建或修改后：按 id 替换，没有时加到末尾 */
  put(item: T): void;
  /** 删除后 */
  drop(id: string): void;
}

export interface AgentTools {
  readonly agentId: string;
  readonly canEdit: ComputedRef<boolean>;
  readonly bindings: ToolCollection<ToolBindingOut>;
  readonly credentials: ToolCollection<HttpCredentialOut>;
}

export const AGENT_TOOLS_KEY: InjectionKey<AgentTools> = Symbol('admin:agent-tools');

type Fetch<T> = (signal: AbortSignal) => Promise<T[]>;

function byName(left: HttpCredentialOut, right: HttpCredentialOut): number {
  return left.name.localeCompare(right.name);
}

function createCollection<T extends { id: string }>(
  fetch: Fetch<T>,
  enabled: () => boolean,
  order?: (left: T, right: T) => number,
): ToolCollection<T> {
  const items = shallowRef<readonly T[]>([]);
  const ready = shallowRef(false);
  const load = useLatestLoad({ onError: showProblem });
  let requested = false;

  function settle(next: readonly T[]): void {
    items.value = order ? [...next].sort(order) : next;
  }

  async function reload(): Promise<void> {
    if (!enabled()) {
      return;
    }
    requested = true;
    await load.run(fetch, (next) => {
      settle(next);
      ready.value = true;
    });
  }

  return {
    items,
    load,
    ready,
    ensure: () => {
      if (!requested) {
        void reload();
      }
    },
    reload,
    byId: (id) => (id ? items.value.find((item) => item.id === id) : undefined),
    put: (item) => {
      const exists = items.value.some((current) => current.id === item.id);
      settle(
        exists
          ? items.value.map((current) => (current.id === item.id ? item : current))
          : [...items.value, item],
      );
    },
    drop: (id) => {
      settle(items.value.filter((item) => item.id !== id));
    },
  };
}

/** 建一份（测试里直接建，经 AGENT_TOOLS_KEY 提供） */
export function createAgentTools(agentId: string, access: AgentToolsAccess = {}): AgentTools {
  const canView = () => toValue(access.canView ?? true);
  return {
    agentId,
    canEdit: computed(() => canView() && toValue(access.canEdit ?? false)),
    bindings: createCollection((signal) => listToolBindings(agentId, signal), canView),
    credentials: createCollection(
      (signal) => listHttpCredentials(agentId, signal),
      canView,
      byName,
    ),
  };
}

/** 详情页调一次：下面的表单、画布、弹窗共用这一份 */
export function provideAgentTools(agentId: string, access: AgentToolsAccess = {}): AgentTools {
  const tools = createAgentTools(agentId, access);
  provide(AGENT_TOOLS_KEY, tools);
  return tools;
}

/** 所在页面提供的那一份；没有提供时为 null */
export function useAgentTools(): AgentTools | null {
  return inject(AGENT_TOOLS_KEY, null);
}
