import {
  computed,
  type ComputedRef,
  inject,
  type InjectionKey,
  type MaybeRefOrGetter,
  provide,
  toValue,
} from 'vue';
import type { Graph } from '../dsl/types';
import { DRAFT_EDITOR_KEY } from '../editor/context';

/**
 * 卡片正文的 props 只有节点和智能体类型（NodeCardProps），模板里的占位符要显示成「节点名 / 输出名」，
 * 节点名得按整张图取：画布调 provideCardGraph(() => props.graph)（只读查看历史版本时是那个版本的图）。
 * 没有提供时退回草稿编辑器的图；都没有时为 null，占位符只能显示节点 id。
 */

const CARD_GRAPH_KEY: InjectionKey<MaybeRefOrGetter<Graph | null>> =
  Symbol('admin:agent-card-graph');

/** 画布里调用一次：下面的节点卡片按这张图取节点名 */
export function provideCardGraph(graph: MaybeRefOrGetter<Graph | null>): void {
  provide(CARD_GRAPH_KEY, graph);
}

/** 卡片所在的图 */
export function useCardGraph(): ComputedRef<Graph | null> {
  const provided = inject(CARD_GRAPH_KEY, null);
  const editor = inject(DRAFT_EDITOR_KEY, null);
  return computed(() =>
    provided === null ? (editor?.graph.value ?? null) : (toValue(provided) ?? null),
  );
}
