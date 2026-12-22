import { inject, type InjectionKey, provide, type Ref } from 'vue';
import type { AgentKind, AnyNode, Graph, Issue, NodeType } from '../dsl/types';
import { type NodeRegistry, nodeRegistry } from '../nodes/registry';
import type { AnyNodeSpec } from '../nodes/spec';

/**
 * 画布内部共用的上下文：WorkflowCanvas 提供，节点外框（NodeFrame）、出口行（OutletRow）、配置面板取用。
 * 卡片在 Vue Flow 的节点里渲染，只拿到 node.data 里的 id，图、问题、只读等都从这里取。
 */
export interface CanvasContext {
  /** 画布显示的图：草稿，或只读查看的那个版本 */
  readonly graph: Readonly<Ref<Graph>>;
  readonly kind: Readonly<Ref<AgentKind>>;
  readonly readonly: Readonly<Ref<boolean>>;
  readonly registry: NodeRegistry;
  /** 节点 id → 节点 */
  readonly nodes: Readonly<Ref<ReadonlyMap<string, AnyNode>>>;
  /** 节点 id → 它的问题 */
  readonly issues: Readonly<Ref<ReadonlyMap<string, readonly Issue[]>>>;
  /** 编辑器的 staleFields：改过、还没保存的，问题标记灰显；只读查看没有 */
  readonly staleFields: Readonly<Ref<ReadonlySet<string>>> | null;
  /** 出口的「+」能新建的节点类型，按节点库的分组 */
  readonly insertable: Readonly<Ref<readonly (readonly AnyNodeSpec[])[]>>;
  /** 新节点要放进容器时（容器的 body 出口、容器里节点的出口）能新建的：只有能放进容器的（M2.4） */
  readonly insertableInContainer: Readonly<Ref<readonly (readonly AnyNodeSpec[])[]>>;
  /** 在 nodeId 的 outletId 出口后面接一个新节点 */
  insertAfter(nodeId: string, outletId: string, type: NodeType): void;
}

const CANVAS_CONTEXT_KEY: InjectionKey<CanvasContext> = Symbol('admin:canvas-context');

export function provideCanvasContext(context: CanvasContext): void {
  provide(CANVAS_CONTEXT_KEY, context);
}

/** 节点外框、出口行里调用；不在画布里（如卡片的单元测试）时为 null */
export function useCanvasContext(): CanvasContext | null {
  return inject(CANVAS_CONTEXT_KEY, null);
}

/**
 * 画布用哪张节点注册表：默认是全局的 nodeRegistry；测试可以 provide 一张自己建的
 * （createNodeRegistry），免得依赖各节点目录正在写的卡片和面板。
 */
export const NODE_REGISTRY_KEY: InjectionKey<NodeRegistry> = Symbol('admin:canvas-node-registry');

export function useCanvasRegistry(): NodeRegistry {
  return inject(NODE_REGISTRY_KEY, nodeRegistry);
}

/**
 * 交给 <VueFlow> 的交互开关，只给测试用：jsdom 里没有 d3-drag 要的真实事件，挂载画布的测试要关掉
 * 拖动和平移（testing/vueflow.ts 的 STATIC_CANVAS）。不提供时用画布自己的设置。
 */
export interface CanvasInteraction {
  readonly nodesDraggable?: boolean;
  readonly panOnDrag?: boolean;
}

export const CANVAS_INTERACTION_KEY: InjectionKey<CanvasInteraction> = Symbol(
  'admin:canvas-interaction',
);

export function useCanvasInteraction(): CanvasInteraction {
  return inject(CANVAS_INTERACTION_KEY, {});
}

/** 配置面板的页签：配置，或这个节点在画布当前显示的运行里的结果 */
export type InspectorTab = 'config' | 'run';
