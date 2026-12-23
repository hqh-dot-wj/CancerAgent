import type { Graph } from '../dsl/types';
import type { NodeRegistry } from '../nodes/registry';
import type { AnyNodeSpec, Milestone } from '../nodes/spec';

/**
 * 节点库的分组和顺序（admin-agent-v1.md 第 4.3 节），出口「+」的菜单也按它排。
 * 组里写的是全部规划的类型；没登记、这种智能体不能用、里程碑没到的不出现，空组不出现。
 */
export const PALETTE_GROUPS = [
  { name: 'basic', types: ['agent', 'llm', 'knowledge_retrieval', 'answer', 'end'] },
  { name: 'logic', types: ['if_else', 'question_classifier', 'iteration', 'loop', 'aggregator'] },
  { name: 'transform', types: ['parameter_extractor', 'template', 'variable_assigner', 'code'] },
  { name: 'external', types: ['tool', 'skill', 'http_request', 'human_input', 'subflow'] },
] as const;

export type PaletteGroupName = (typeof PALETTE_GROUPS)[number]['name'];

export interface PaletteGroup {
  readonly name: PaletteGroupName;
  readonly specs: readonly AnyNodeSpec[];
}

export interface PaletteOptions {
  /** 要放进容器里（M2.4）：只列能放进容器的 */
  readonly inContainer?: boolean;
  /** 按哪个里程碑过滤，默认 CURRENT_MILESTONE（测试里写死，不跟着里程碑推进变） */
  readonly milestone?: Milestone;
}

/**
 * 能新建的节点，按组排：这种智能体能用、里程碑到了的（registry.available）；
 * 整张图只能有一个的（开始、结束）已经有了就不再出现。
 */
export function paletteGroups(
  registry: NodeRegistry,
  graph: Graph,
  options: PaletteOptions = {},
): PaletteGroup[] {
  const available = new Map<string, AnyNodeSpec>(
    registry.available(graph.kind, options.milestone).map((spec) => [spec.type, spec]),
  );
  const present = new Set((graph.nodes ?? []).map((node) => node.type));
  const usable = (spec: AnyNodeSpec | undefined): spec is AnyNodeSpec =>
    spec !== undefined &&
    !(spec.singleton && present.has(spec.type)) &&
    (!options.inContainer || spec.allowInContainer);
  return PALETTE_GROUPS.map((group) => ({
    name: group.name,
    specs: group.types.map((type) => available.get(type)).filter(usable),
  })).filter((group) => group.specs.length > 0);
}

/** 从节点库拖到画布上：dataTransfer 里这个类型的值是节点类型 */
export const PALETTE_DRAG_TYPE = 'application/x-agent-node';
