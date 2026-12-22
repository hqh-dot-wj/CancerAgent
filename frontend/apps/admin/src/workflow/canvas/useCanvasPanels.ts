import type { VueFlowInstance } from '@xyflow/vue';
import {
  computed,
  type ComputedRef,
  nextTick,
  ref,
  type Ref,
  watch,
  type WritableComputedRef,
} from 'vue';
import { findNode } from '../dsl/graph';
import type { AnyNode, Graph } from '../dsl/types';
import type { InspectorTab } from './context';
import type { RunBridge } from './runBridge';
import type { FlowState } from './useFlowState';

/**
 * 画布右侧的配置区（admin-agent-v1.md 第 4.4、4.6 节）：选中一个节点时是它的配置面板，
 * 「流程设置」打开时是流程设置，两者互斥。问题定位（focusField）：选中并居中那个节点、打开面板、
 * 聚焦字段；整张图的 limits、会话变量的问题打开流程设置。
 * 单节点试跑（经面板头或右键菜单）之后，桥上换成那次运行、里面有这个节点时，选中它并切到「运行」页签。
 */

/** 能定位字段的配置区：Inspector、GraphSettings 的 expose */
export interface FieldFocusable {
  focusField(nodeId: string | null, path: string | null): boolean;
}

export interface CanvasPanelsOptions {
  readonly graph: Readonly<Ref<Graph>>;
  readonly state: Pick<FlowState, 'selectedNodes' | 'select'>;
  readonly flow: Pick<VueFlowInstance, 'fitView'>;
  readonly bridge: RunBridge | null;
  readonly inspector: Readonly<Ref<FieldFocusable | undefined>>;
  readonly settings: Readonly<Ref<FieldFocusable | undefined>>;
}

export interface CanvasPanels {
  readonly settingsOpen: Readonly<Ref<boolean>>;
  /** 配置面板显示的节点：只选中了一个、而且在图里 */
  readonly panelNode: ComputedRef<AnyNode | null>;
  readonly tab: WritableComputedRef<InspectorTab>;
  /** 配置区开着（面板或流程设置） */
  readonly open: ComputedRef<boolean>;
  openNode(nodeId: string, tab?: InspectorTab): void;
  toggleSettings(): void;
  close(): void;
  focusField(nodeId: string | null, path: string | null): boolean;
  /** 试跑：记下节点，等桥上出现那次运行 */
  testNode(nodeId: string): void;
}

/** 流程设置里的字段：图上的 limits 和会话变量 */
const SETTINGS_PATHS = ['/limits', '/conversation_variables'];
const FOCUS_ZOOM = 1;
const FOCUS_DURATION_MS = 300;

function isSettingsPath(path: string | null): boolean {
  return SETTINGS_PATHS.some((prefix) => path === prefix || path?.startsWith(`${prefix}/`));
}

/** 试跑之后跟到那次运行：桥上换成新的 runId、只有这一个节点时就是它（完整运行不跟） */
function useTestFollow(bridge: RunBridge | null, follow: (nodeId: string) => void) {
  let pending: { readonly nodeId: string; readonly runId: string | null } | null = null;
  watch(
    () => bridge?.view.value ?? null,
    (view) => {
      if (!pending || !view || view.runId === pending.runId || view.nodes.size === 0) {
        return;
      }
      const { nodeId } = pending;
      pending = null;
      if (view.nodes.size === 1 && view.nodes.has(nodeId)) {
        follow(nodeId);
      }
    },
  );
  return (nodeId: string): void => {
    if (bridge) {
      pending = { nodeId, runId: bridge.view.value?.runId ?? null };
      bridge.testNode(nodeId);
    }
  };
}

/** 配置面板的页签按节点记：换了节点回到「配置」 */
function usePanelTab(
  panelNode: ComputedRef<AnyNode | null>,
  tabOf: Ref<{ nodeId: string; tab: InspectorTab } | null>,
): WritableComputedRef<InspectorTab> {
  return computed<InspectorTab>({
    get: () => {
      const current = tabOf.value;
      return current && current.nodeId === panelNode.value?.id ? current.tab : 'config';
    },
    set: (next) => {
      const nodeId = panelNode.value?.id;
      tabOf.value = nodeId ? { nodeId, tab: next } : null;
    },
  });
}

interface FocusTargets {
  readonly options: CanvasPanelsOptions;
  openNode(nodeId: string): void;
  openSettings(): void;
}

/** 问题定位：整张图的设置打开流程设置；节点的选中、居中、打开面板。字段等下一次渲染出来再聚焦 */
function focusIn(targets: FocusTargets, nodeId: string | null, path: string | null): boolean {
  const { graph, flow, inspector, settings } = targets.options;
  if (nodeId === null) {
    if (!isSettingsPath(path)) {
      return false;
    }
    targets.openSettings();
    void nextTick(() => settings.value?.focusField(null, path));
    return true;
  }
  if (!findNode(graph.value, nodeId)) {
    return false;
  }
  targets.openNode(nodeId);
  void flow.fitView({ nodes: [{ id: nodeId }], maxZoom: FOCUS_ZOOM, duration: FOCUS_DURATION_MS });
  void nextTick(() => inspector.value?.focusField(nodeId, path));
  return true;
}

export function useCanvasPanels(options: CanvasPanelsOptions): CanvasPanels {
  const { graph, state, bridge } = options;
  const settingsOpen = ref(false);
  const tabOf = ref<{ nodeId: string; tab: InspectorTab } | null>(null);

  const panelNode = computed(() => {
    const ids = state.selectedNodes.value;
    const [id] = ids;
    return settingsOpen.value || ids.size !== 1 || id === undefined
      ? null
      : (findNode(graph.value, id) ?? null);
  });
  const tab = usePanelTab(panelNode, tabOf);

  // 在画布上选中了节点：流程设置让位给节点面板
  watch(state.selectedNodes, (ids) => {
    if (ids.size > 0) {
      settingsOpen.value = false;
    }
  });

  function openNode(nodeId: string, next: InspectorTab = 'config'): void {
    settingsOpen.value = false;
    state.select([nodeId]);
    tabOf.value = { nodeId, tab: next };
  }

  function openSettings(): void {
    state.select([]);
    settingsOpen.value = true;
  }

  return {
    settingsOpen,
    panelNode,
    tab,
    open: computed(() => settingsOpen.value || panelNode.value !== null),
    openNode,
    toggleSettings: () => (settingsOpen.value ? (settingsOpen.value = false) : openSettings()),
    close: () => {
      settingsOpen.value = false;
      state.select([]);
    },
    focusField: (nodeId, path) => focusIn({ options, openNode, openSettings }, nodeId, path),
    testNode: useTestFollow(bridge, (nodeId) => openNode(nodeId, 'run')),
  };
}
