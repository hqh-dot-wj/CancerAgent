import { uniqueFieldName } from '../../controls/fieldDecl';
import { VAR_TYPES } from '../../controls/labels';
import { CONTAINER_INDEX } from '../../dsl/nodeIo';
import type { ScopeVariable } from '../../dsl/scope';
import { childIds } from '../../dsl/structure';
import type { Graph, NodeConfigOf, NodeOf, VarType } from '../../dsl/types';

/**
 * 循环节点（agent-v1.md 第 28.1 节）的就地规则，同后端 app/agent/dsl/nodes/loop.py：
 * 最多 1–100 轮、默认 10；循环变量、每轮后的更新各 0–10 个；循环变量的类型不含文件，
 * 名字不能是 index、iterations（容器变量和输出占着）。每轮先更新循环变量，再判断结束条件。
 */

export type LoopConfig = NodeConfigOf<'loop'>;
export type LoopVariable = NonNullable<LoopConfig['variables']>[number];
export type LoopUpdate = NonNullable<LoopConfig['updates']>[number];

export const LOOP_ITERATIONS_MIN = 1;
export const LOOP_ITERATIONS_MAX = 100;
export const LOOP_ITERATIONS_DEFAULT = 10;
export const LOOP_VARIABLES_MAX = 10;
export const LOOP_UPDATES_MAX = 10;
export const LOOP_RESERVED_NAMES: readonly string[] = [CONTAINER_INDEX, 'iterations'];
const FILE_TYPES: ReadonlySet<VarType> = new Set<VarType>(['file', 'array[file]']);
/** 循环变量能用的类型：文件类的不行 */
export const LOOP_VARIABLE_TYPES: readonly VarType[] = VAR_TYPES.filter(
  (type) => !FILE_TYPES.has(type),
);

const NAME_PREFIX = 'var';
const DEFAULT_TYPE: VarType = 'string';

/** 同共用样例 default-configs.json */
export function defaultLoopConfig(): LoopConfig {
  return {
    max_iterations: LOOP_ITERATIONS_DEFAULT,
    variables: [],
    break_condition: null,
    updates: [],
  };
}

export function variablesOf(node: NodeOf<'loop'>): readonly LoopVariable[] {
  return node.config?.variables ?? [];
}

export function updatesOf(node: NodeOf<'loop'>): readonly LoopUpdate[] {
  return node.config?.updates ?? [];
}

/** 新的循环变量：var_1、var_2……，文本，没有初值 */
export function newLoopVariable(variables: readonly LoopVariable[]): LoopVariable {
  return { name: uniqueFieldName(NAME_PREFIX, variables), type: DEFAULT_TYPE, initial: null };
}

/** 换类型：初值多半对不上新类型了，清掉 */
export function retypeVariable(item: LoopVariable, type: VarType): LoopVariable {
  return { ...item, type, initial: null };
}

/** 新的一项更新：先给还没更新过的第一个循环变量 */
export function newLoopUpdate(
  variables: readonly LoopVariable[],
  updates: readonly LoopUpdate[],
): LoopUpdate {
  const taken = new Set(updates.map((item) => item.variable));
  const next = variables.find((item) => item.name && !taken.has(item.name));
  return { variable: next?.name ?? '', value: null };
}

/** 循环变量的类型；名字为空或找不到时为 null */
export function variableType(variables: readonly LoopVariable[], name: string): VarType | null {
  return name ? (variables.find((item) => item.name === name)?.type ?? null) : null;
}

/** 「每轮后更新」的取值：直接放在容器里的节点的输出，或这个循环的容器变量 */
export function updateSources(graph: Graph, loopId: string): (item: ScopeVariable) => boolean {
  const inner = childIds(graph, loopId);
  return (item) =>
    (item.source === 'node' && inner.has(item.namespace)) ||
    (item.source === 'container' && item.namespace === loopId);
}
