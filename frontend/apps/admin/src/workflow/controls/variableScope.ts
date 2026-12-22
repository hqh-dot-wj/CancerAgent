import { defineComponent, inject, type InjectionKey, provide } from 'vue';
import { availableVariables, bodyVariables, type ScopeVariable } from '../dsl/scope';
import type { Graph } from '../dsl/types';

/**
 * 变量选择（VariableSelect、VariablePicker）和条件编辑器的候选从哪里来：默认是 nodeId 这个节点的配置里
 * 能引用的（availableVariables）。迭代、循环每轮跑完时取值的字段（迭代的「收集的输出」，循环的结束条件、
 * 「每轮后更新」）用容器每轮跑完时的作用域（bodyVariables，agent-v1.md 第 28.1 节），由 BodyScope 包住
 * 这几个字段时提供。
 */
export type VariableScope = (graph: Graph, nodeId: string) => readonly ScopeVariable[];

const VARIABLE_SCOPE_KEY: InjectionKey<VariableScope> = Symbol('admin:variable-scope');

export function provideVariableScope(scope: VariableScope): void {
  provide(VARIABLE_SCOPE_KEY, scope);
}

export function useVariableScope(): VariableScope {
  return inject(VARIABLE_SCOPE_KEY, availableVariables);
}

/** 包住容器每轮跑完时取值的字段：里面的变量选择列 bodyVariables（nodeId 是容器自己） */
export const BodyScope = defineComponent({
  name: 'BodyScope',
  setup(_, { slots }) {
    provideVariableScope(bodyVariables);
    return () => slots.default?.();
  },
});
