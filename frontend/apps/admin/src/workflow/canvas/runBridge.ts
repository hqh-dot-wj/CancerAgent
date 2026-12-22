/**
 * 画布和调试面板之间的桥（admin-agent-v1.md 第 5.5、5.6 节）。编排页签（BuildTab）建一个并 provide：
 * - 调试面板写：画布上显示哪次运行的节点状态（setView），登记「试跑」「从这里运行」的实现（register）；
 * - 画布读：节点状态、两个动作能不能点，点了调 testNode、runFrom。
 * 只读查看历史版本时没有桥（useRunBridge 返回 null）：画布不显示运行状态，也没有这两个动作。
 */
import type { NodeRunStatus, ToolCallState } from '@agent-platform/chat-ui';
import {
  computed,
  type ComputedRef,
  inject,
  type InjectionKey,
  provide,
  type Ref,
  shallowRef,
  type ShallowRef,
} from 'vue';

/** 节点在画布上的运行状态；reused：从这里往下跑时沿用基准运行的结果，没有重跑 */
export type CanvasNodeStatus = NodeRunStatus | 'reused';

/** 容器里的节点（M2.4）显示的那一轮：序号从 0 起；总数是迭代的总项数，循环和历史步骤里没有，为 null */
export interface CanvasNodeRound {
  readonly index: number;
  readonly total: number | null;
}

export interface CanvasNodeRun {
  readonly status: CanvasNodeStatus;
  /** 毫秒；还在跑、沿用、跳过时为 null */
  readonly elapsedMs: number | null;
  /** 失败时的错误码，卡片上按 agentRuns.errorCodes.<CODE> 显示 */
  readonly errorCode: string | null;
  /**
   * 沿用的节点：它的步骤在哪次运行里。连着「从这里往下跑」时，基准本身也是沿用的，
   * 步骤可能在更早的基准里，要顺着 base_run_id 往前找；其余节点不填
   */
  readonly sourceRunId?: string;
  /** 事件流归并出的工具调用：只在当前会话的运行里有，节点还在跑或停着时「运行」页签用它 */
  readonly toolCalls?: readonly ToolCallState[];
  /** 容器里的节点：卡片写「第 n / 总数 轮」，没有总数写「第 n 轮」 */
  readonly round?: CanvasNodeRound;
}

/** 画布显示的一次运行 */
export interface CanvasRunView {
  readonly runId: string;
  /** from_node 的基准运行；状态为 reused 的节点，步骤所在的运行见各自的 sourceRunId */
  readonly baseRunId: string | null;
  /** 键是节点 id；不在里面的节点没有状态（没走到，或单节点试跑时的其余节点） */
  readonly nodes: ReadonlyMap<string, CanvasNodeRun>;
}

/** 调试面板登记的实现 */
export interface RunActions {
  /** 单节点试跑：先 flush，再打开 SingleNodeDialog */
  testNode(nodeId: string): void;
  /** 从这里往下跑：用当前调试会话里最近一次已结束的运行作基准 */
  runFrom(nodeId: string): void;
  /** 有 edit、没有在跑的运行 */
  readonly canTest: Readonly<Ref<boolean>>;
  /** 同上，另要有已结束的基准运行 */
  readonly canRunFrom: Readonly<Ref<boolean>>;
}

export interface RunBridge {
  readonly view: Readonly<ShallowRef<CanvasRunView | null>>;
  readonly canTest: ComputedRef<boolean>;
  readonly canRunFrom: ComputedRef<boolean>;
  /** 画布调；没有登记实现、或不能点时什么也不做 */
  testNode(nodeId: string): void;
  runFrom(nodeId: string): void;
  /** 调试面板调：null 时画布清掉运行状态 */
  setView(view: CanvasRunView | null): void;
  /** 调试面板挂载时登记，返回的函数在卸载时调；后登记的替换先登记的 */
  register(actions: RunActions): () => void;
}

export interface RunBridgeOptions {
  /** 画布发起试跑、从这里运行时调：编排页签据此展开收起的调试面板 */
  onAction?: () => void;
}

export function createRunBridge(options: RunBridgeOptions = {}): RunBridge {
  const view = shallowRef<CanvasRunView | null>(null);
  const actions = shallowRef<RunActions | null>(null);

  function trigger(allowed: boolean, run: (current: RunActions) => void): void {
    const current = actions.value;
    if (current === null || !allowed) {
      return;
    }
    options.onAction?.();
    run(current);
  }

  const canTest = computed(() => actions.value?.canTest.value ?? false);
  const canRunFrom = computed(() => actions.value?.canRunFrom.value ?? false);
  return {
    view,
    canTest,
    canRunFrom,
    testNode: (nodeId) => trigger(canTest.value, (current) => current.testNode(nodeId)),
    runFrom: (nodeId) => trigger(canRunFrom.value, (current) => current.runFrom(nodeId)),
    setView: (next) => {
      view.value = next;
    },
    register: (next) => {
      actions.value = next;
      return () => {
        if (actions.value === next) {
          actions.value = null;
        }
      };
    },
  };
}

const RUN_BRIDGE_KEY: InjectionKey<RunBridge> = Symbol('admin:agent-run-bridge');

export function provideRunBridge(bridge: RunBridge): void {
  provide(RUN_BRIDGE_KEY, bridge);
}

/** 没有提供桥（只读查看历史版本）时为 null */
export function useRunBridge(): RunBridge | null {
  return inject(RUN_BRIDGE_KEY, null);
}
