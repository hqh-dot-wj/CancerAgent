<script setup lang="ts">
import '@xyflow/vue/style.css';
import { Background, setupVueFlow, VueFlow } from '@xyflow/vue';
import { computed, inject, ref, toRef } from 'vue';
import type { LimitBounds } from '@/api/agents';
import { useAppStore } from '@/stores/app';
import { provideCardGraph } from '../controls/cardGraph';
import type { GraphOp } from '../dsl/graph';
import type { Point } from '../dsl/structure';
import type { Graph, Issue } from '../dsl/types';
import { DRAFT_EDITOR_KEY } from '../editor/context';
import { connectionValidator } from './connect';
import ContainerNode from './ContainerNode.vue';
import { provideCanvasContext, useCanvasInteraction, useCanvasRegistry } from './context';
import GraphSettings from './GraphSettings.vue';
import { selectedContainer } from './insert';
import Inspector from './Inspector.vue';
import { GRID } from './layout';
import { issuesByNode } from './mapping';
import { type NodeMenuAction, nodeMenuActions, type RunAbility } from './menuActions';
import NodeFrame from './NodeFrame.vue';
import NodeMenu from './NodeMenu.vue';
import Palette from './Palette.vue';
import { PALETTE_DRAG_TYPE, paletteGroups } from './palette';
import { useRunBridge } from './runBridge';
import { isEditableTarget, type ShortcutAction, shortcutOf } from './shortcuts';
import { useCanvasEditing } from './useCanvasEditing';
import { useCanvasPanels } from './useCanvasPanels';
import { useFlowState } from './useFlowState';
import { useNodeMenu } from './useNodeMenu';

/**
 * 画布（admin-agent-v1.md 第 4 节）。props、emits、插槽是契约（M2.2 骨架）：
 * - 草稿图推导 Vue Flow 的数据（受控模式），不反向同步；拖动、连线、删除和配置面板里的修改都 emit('apply', op)；
 * - readonly：不能拖、不能连线、没有节点库和「+」，能选中节点看只读的配置面板（没有 edit，或只读查看历史版本）；
 * - 运行状态、「试跑」「从这里运行」走 useRunBridge()，没有桥时都不出现；
 * - 插槽 run：配置面板「运行」页签的内容，编排页签放 NodeRunTab。
 * 左边是节点库，右边是配置区（节点面板或流程设置，互斥）。根元素是单个 div，撑满父元素（外面给的 class 落在它上面）。
 * 容器（迭代、循环，M2.4）画成 ContainerNode，别的节点画成 NodeFrame；选中容器（或容器里的节点）时，
 * 节点库只列能放进容器的，点一下、拖进来的都加到这个容器里。
 * 快捷键在根元素上听：撤销重做在画布和配置区里都生效，删除只在画布上；输入框、CodeMirror 里的按键不管。
 * 对外另 expose：focusField（问题定位）、arrange（整理）、toggleSettings、closePanel、settingsOpen、panelOpen。
 */
defineOptions({ name: 'WorkflowCanvas' });

const props = withDefaults(
  defineProps<{
    graph: Graph;
    readonly?: boolean;
    /** 保存后服务端返回的问题；只读查看历史版本时不给 */
    issues?: readonly Issue[];
    /** 流程设置里运行上限的范围；只读查看时不给 */
    limitBounds?: LimitBounds | null;
  }>(),
  { readonly: false, issues: () => [], limitBounds: null },
);

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const slots = defineSlots<{ run?(props: { nodeId: string }): unknown }>();

const MIN_ZOOM = 0.25;
const MAX_ZOOM = 2;
const SNAP_GRID: [number, number] = [GRID, GRID];

const flow = setupVueFlow();
const registry = useCanvasRegistry();
const interaction = useCanvasInteraction();
const bridge = useRunBridge();
const editor = inject(DRAFT_EDITOR_KEY, null);
const app = useAppStore();
const root = ref<HTMLElement>();
const pane = ref<HTMLElement>();
const inspector = ref<InstanceType<typeof Inspector>>();
const settings = ref<InstanceType<typeof GraphSettings>>();

const graph = toRef(props, 'graph');
const editable = computed(() => !props.readonly);

function apply(op: GraphOp): void {
  if (editable.value) {
    emit('apply', op);
  }
}

const state = useFlowState({
  graph,
  issues: toRef(props, 'issues'),
  isContainer: isContainerType,
  apply,
});
const editing = useCanvasEditing({ graph, registry, flow, state, editable, apply });
const panels = useCanvasPanels({ graph, state, flow, bridge, inspector, settings });
const { panelNode, settingsOpen, tab: inspectorTab } = panels;

const nodesById = computed(() => new Map((props.graph.nodes ?? []).map((node) => [node.id, node])));
const mainGroups = computed(() => (editable.value ? paletteGroups(registry, props.graph) : []));
const innerGroups = computed(() =>
  editable.value ? paletteGroups(registry, props.graph, { inContainer: true }) : [],
);
/** 节点库往哪个容器里加；为 null 时加在主图上 */
const target = computed(() => selectedContainer(props.graph, state.selectedNodes.value));
const palette = computed(() => (target.value ? innerGroups.value : mainGroups.value));
/** 图里出现的节点类型：每种都经 #node-<type> 插槽画成 NodeFrame（没登记的类型也画，显示暂不支持） */
const nodeTypes = computed(() => [...new Set((props.graph.nodes ?? []).map((node) => node.type))]);
const validator = connectionValidator(() => props.graph);
const colorMode = computed(() => (app.dark ? 'dark' : 'light'));

function openCreated(nodeId: string | null): void {
  if (nodeId) {
    panels.openNode(nodeId);
  }
}

provideCardGraph(() => props.graph);
provideCanvasContext({
  graph,
  kind: computed(() => props.graph.kind),
  readonly: toRef(props, 'readonly'),
  registry,
  nodes: nodesById,
  issues: computed(() => issuesByNode(props.issues)),
  staleFields: editor?.staleFields ?? null,
  insertable: computed(() => mainGroups.value.map((group) => group.specs)),
  insertableInContainer: computed(() => innerGroups.value.map((group) => group.specs)),
  insertAfter: (nodeId, outletId, type) => openCreated(editing.insertAfter(nodeId, outletId, type)),
});

// ---------------------------------------------------------------- 右键菜单、面板头的动作

function runAbility(): RunAbility | null {
  return bridge ? { canTest: bridge.canTest.value, canRunFrom: bridge.canRunFrom.value } : null;
}

function actionsOf(nodeId: string): NodeMenuAction[] {
  const node = nodesById.value.get(nodeId);
  if (!node) {
    return [];
  }
  const spec = registry.lookup(node.type);
  return nodeMenuActions({ type: node.type, spec, editable: editable.value, run: runAbility() });
}

function runAction(nodeId: string, action: NodeMenuAction): void {
  const handlers: Readonly<Record<NodeMenuAction, () => void>> = {
    test: () => panels.testNode(nodeId),
    runFrom: () => bridge?.runFrom(nodeId),
    duplicate: () => openCreated(editing.duplicate(nodeId)),
    delete: () => editing.remove([nodeId]),
  };
  handlers[action]();
}

const {
  menu: contextMenu,
  open: openContextMenu,
  select: selectMenuAction,
  close: closeContextMenu,
} = useNodeMenu({ root, actionsOf, run: runAction });

function onPanelAction(action: NodeMenuAction): void {
  if (panelNode.value) {
    runAction(panelNode.value.id, action);
  }
}

// ---------------------------------------------------------------- 快捷键

function runShortcut(action: ShortcutAction, target: EventTarget | null): boolean {
  if (action === 'undo' || action === 'redo') {
    if (!editor) {
      return false;
    }
    editor[action]();
    return true;
  }
  // 删除只在画布上：焦点在配置区时按 Backspace 不该删掉正在配置的节点
  if (!(target instanceof Node) || !pane.value?.contains(target)) {
    return false;
  }
  editing.remove([...state.selectedNodes.value], state.selectedEdgeKeys());
  return true;
}

function onKeydown(event: KeyboardEvent): void {
  const action = shortcutOf(event);
  if (action && editable.value && !isEditableTarget(event.target)) {
    if (runShortcut(action, event.target)) {
      event.preventDefault();
    }
  }
}

// ---------------------------------------------------------------- 节点库

function viewportCenter(): Point | null {
  const rect = pane.value?.getBoundingClientRect();
  if (!rect) {
    return null;
  }
  return flow.screenToFlowPosition({
    x: rect.left + rect.width / 2,
    y: rect.top + rect.height / 2,
  });
}

function onPick(type: string): void {
  if (target.value) {
    openCreated(editing.insertInto(target.value, type, null));
    return;
  }
  const center = viewportCenter();
  if (center) {
    openCreated(editing.insertAt(type, center, true));
  }
}

function onDragOver(event: DragEvent): void {
  if (editable.value && event.dataTransfer?.types.includes(PALETTE_DRAG_TYPE)) {
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
  }
}

function onDrop(event: DragEvent): void {
  const type = event.dataTransfer?.getData(PALETTE_DRAG_TYPE);
  if (!type || !editable.value) {
    return;
  }
  event.preventDefault();
  const point = flow.screenToFlowPosition({ x: event.clientX, y: event.clientY });
  openCreated(
    target.value
      ? editing.insertInto(target.value, type, point)
      : editing.insertAt(type, point, false),
  );
}

function isContainerType(type: string): boolean {
  return registry.lookup(type)?.container === true;
}

defineExpose({
  focusField: panels.focusField,
  arrange: editing.arrange,
  toggleSettings: panels.toggleSettings,
  closePanel: panels.close,
  settingsOpen,
  panelOpen: panels.open,
});
</script>

<template>
  <div ref="root" class="workflow-canvas" :class="{ 'is-readonly': readonly }" @keydown="onKeydown">
    <Palette v-if="palette.length > 0" :groups="palette" @pick="onPick" />
    <div
      ref="pane"
      class="workflow-canvas__pane"
      tabindex="-1"
      @dragover="onDragOver"
      @drop="onDrop"
    >
      <VueFlow
        :nodes="state.nodes.value"
        :edges="state.edges.value"
        :is-valid-connection="validator"
        :delete-key-code="null"
        :min-zoom="MIN_ZOOM"
        :max-zoom="MAX_ZOOM"
        :snap-to-grid="true"
        :snap-grid="SNAP_GRID"
        :fit-view="true"
        :nodes-draggable="interaction.nodesDraggable ?? editable"
        :nodes-connectable="editable"
        :edges-reconnectable="false"
        :pan-on-drag="interaction.panOnDrag ?? true"
        :force-color-mode="colorMode"
        @nodes-change="state.onNodesChange"
        @edges-change="state.onEdgesChange"
        @connect="editing.connect"
        @node-context-menu="openContextMenu"
        @pane-click="closeContextMenu"
        @move-start="closeContextMenu"
      >
        <template v-for="type in nodeTypes" :key="type" #[`node-${type}`]="node">
          <ContainerNode
            v-if="isContainerType(type)"
            :id="node.id"
            :data="node.data"
            :selected="node.selected"
          />
          <NodeFrame v-else :id="node.id" :data="node.data" :selected="node.selected" />
        </template>
        <Background :gap="GRID" />
      </VueFlow>
    </div>
    <NodeMenu
      v-if="contextMenu"
      :position="contextMenu.position"
      :actions="contextMenu.actions"
      @select="selectMenuAction"
      @close="closeContextMenu"
    />
    <aside v-if="panelNode || settingsOpen" class="workflow-canvas__side">
      <Inspector
        v-if="panelNode"
        ref="inspector"
        v-model:tab="inspectorTab"
        :graph="graph"
        :node="panelNode"
        :readonly="readonly"
        :issues="issues"
        @apply="apply"
        @action="onPanelAction"
        @close="panels.close"
      >
        <template v-if="slots.run" #run="{ nodeId }">
          <slot name="run" :node-id="nodeId" />
        </template>
      </Inspector>
      <GraphSettings
        v-else
        ref="settings"
        :graph="graph"
        :readonly="readonly"
        :issues="issues"
        :limit-bounds="limitBounds"
        @apply="apply"
        @close="panels.close"
      />
    </aside>
  </div>
</template>

<style scoped lang="scss">
.workflow-canvas {
  position: relative;
  display: flex;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  background: var(--ap-bg-page);
  border: 1px solid var(--ap-border-color);
  border-radius: 4px;

  &__pane {
    position: relative;
    flex: 1;
    min-width: 0;
    outline: none;
  }

  // 配置区：FieldDeclEditor 的表格最小宽 760px，比这窄时表格横向滚动
  &__side {
    flex: none;
    width: 400px;
    min-height: 0;
    background: var(--ap-bg-surface);
    border-left: 1px solid var(--ap-border-color);
  }

  :deep(.vue-flow__edge-path) {
    stroke-width: 1.5;
  }

  :deep(.vue-flow__edge.selected .vue-flow__edge-path) {
    stroke: var(--el-color-primary);
  }

  :deep(.vue-flow__edge.is-faulty .vue-flow__edge-path) {
    stroke: var(--el-color-danger);
  }
}
</style>
