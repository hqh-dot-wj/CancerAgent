/**
 * 节点注册表（docs/design/admin-agent-v1.md 第 4.3 节）。骨架里是空表。
 * - 每种节点在 nodes/<type>/index.ts 里调 registerNode({...}) 登记一项；
 * - nodes/index.ts 汇总导入各个目录，应用启动时导入它一次，之后各处从 nodeRegistry 查；
 * - 没登记的类型（还没做的，或以后的版本建的 skill）查出来是 undefined：显示「暂不支持的节点」。
 */
import type { AgentKind, NodeType } from '../dsl/types';
import { type AnyNodeSpec, MILESTONES, type Milestone, type NodeSpec } from './spec';

/** 节点库列到哪个里程碑：M3.1 起开放代码节点（executor-v1.md 9.1） */
export const CURRENT_MILESTONE: Milestone = 'M3';

export interface NodeRegistry {
  /** 登记一种节点；同一类型登记两次时报错 */
  register(spec: AnyNodeSpec): void;
  /** 按类型取登记项；没登记时为 undefined */
  get<T extends NodeType>(type: T): NodeSpec<T> | undefined;
  /** 同 get，类型是草稿里读到的任意字符串 */
  lookup(type: string): AnyNodeSpec | undefined;
  /** 全部登记项，按登记顺序 */
  all(): AnyNodeSpec[];
  /** 这种智能体能用、里程碑不晚于 milestone（默认 CURRENT_MILESTONE）的登记项：节点库列的就是这些 */
  available(kind: AgentKind, milestone?: Milestone): AnyNodeSpec[];
}

/** milestone 是否已到（不晚于 current） */
export function milestoneReached(
  milestone: Milestone,
  current: Milestone = CURRENT_MILESTONE,
): boolean {
  return MILESTONES.indexOf(milestone) <= MILESTONES.indexOf(current);
}

/** 建一张独立的表：全局的是 nodeRegistry，测试可以另建一张 */
export function createNodeRegistry(specs: readonly AnyNodeSpec[] = []): NodeRegistry {
  const byType = new Map<string, AnyNodeSpec>();

  function register(spec: AnyNodeSpec): void {
    if (byType.has(spec.type)) {
      throw new Error(`节点类型 ${spec.type} 登记了两次`);
    }
    byType.set(spec.type, spec);
  }

  specs.forEach(register);
  return {
    register,
    // 按 spec.type 存的，取出来的就是这种节点的登记项
    get: <T extends NodeType>(type: T) => byType.get(type) as NodeSpec<T> | undefined,
    lookup: (type) => byType.get(type),
    all: () => [...byType.values()],
    available: (kind, milestone = CURRENT_MILESTONE) =>
      [...byType.values()].filter(
        (spec) => spec.kinds.includes(kind) && milestoneReached(spec.milestone, milestone),
      ),
  };
}

/** 全局注册表：表单、画布、问题列表都从这里取类型名、出口和输出 */
export const nodeRegistry: NodeRegistry = createNodeRegistry();

/**
 * 登记函数：按 type 推断 config 的类型，defaultConfig、outlets、outputs 的参数不用另标。
 * @example registerNode({ type: 'answer', milestone: 'M2.1', icon: ChatDotRound, … });
 */
export function registerNode(spec: AnyNodeSpec): void {
  nodeRegistry.register(spec);
}
