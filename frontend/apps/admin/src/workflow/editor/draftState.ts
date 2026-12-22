import { computed, type ComputedRef, ref, type Ref, shallowRef, type ShallowRef } from 'vue';
import type { DraftOut } from '@/api/agents';
import type { Graph, Issue } from '../dsl/types';
import type { DraftMeta, SaveStatus } from './context';

/**
 * 草稿编辑器内部的状态（admin-agent-v1.md 第 3.2 节），加载、修改、保存几个模块共用。
 * 对外只经 useDraftEditor 返回的 DraftEditor 暴露只读的部分。
 */
export interface DraftState {
  readonly agentId: string;
  readonly graph: ShallowRef<Graph | null>;
  readonly meta: ShallowRef<DraftMeta | null>;
  readonly saveStatus: Ref<SaveStatus>;
  /** 本地修改的计数：每次修改、撤销、重做加 1 */
  readonly edits: Ref<number>;
  /** 服务端已经有了第几次修改之后的图 */
  readonly savedEdits: Ref<number>;
  readonly dirty: ComputedRef<boolean>;
  /** 草稿的 DSL 版本或类型这里处理不了（DSL_VERSION_UNSUPPORTED、AGENT_KIND_MISMATCH）：转为只读 */
  readonly unsupported: Ref<boolean>;
  /** 智能体已被删除（保存时 404 AGENT_NOT_FOUND）：没保存的修改存不上了，不再保存，离开时也不拦 */
  readonly gone: Ref<boolean>;
  /** showIssues 给的问题；保存成功、重新加载后换回保存的结果 */
  readonly shown: ShallowRef<readonly Issue[] | null>;
  readonly issueListOpen: Ref<boolean>;
  /** 字段（issueKey）→ 最后一次改它是第几次修改 */
  readonly stale: Map<string, number>;
  readonly staleFields: ShallowRef<ReadonlySet<string>>;
  /** 服务端以结构错误拒绝的图（400 GRAPH_INVALID）：原样重发还是被拒，不再自动发 */
  rejected: Graph | null;
  /** 每次换上服务端的草稿加 1：在这之前发出的保存回来时丢掉 */
  generation: number;
}

export function createDraftState(agentId: string): DraftState {
  const edits = ref(0);
  const savedEdits = ref(0);
  return {
    agentId,
    graph: shallowRef<Graph | null>(null),
    meta: shallowRef<DraftMeta | null>(null),
    saveStatus: ref<SaveStatus>('idle'),
    edits,
    savedEdits,
    dirty: computed(() => edits.value !== savedEdits.value),
    unsupported: ref(false),
    gone: ref(false),
    shown: shallowRef<readonly Issue[] | null>(null),
    issueListOpen: ref(false),
    stale: new Map(),
    staleFields: shallowRef<ReadonlySet<string>>(new Set()),
    rejected: null,
    generation: 0,
  };
}

/** 接口的草稿 → 编辑器的 meta；每次都是新对象 */
export function toMeta(draft: DraftOut, etag: string | undefined): DraftMeta {
  return {
    revision: draft.revision,
    etag: etag ?? '',
    shape: draft.shape,
    issues: draft.issues,
    hasUnpublishedChanges: draft.has_unpublished_changes,
    limitBounds: draft.limit_bounds,
  };
}

/** 记下这次修改改过的字段（issueKey）；拖动、整理只改位置，没有字段 */
export function markStale(state: DraftState, fields: readonly string[]): void {
  if (fields.length === 0) {
    return;
  }
  for (const field of fields) {
    state.stale.set(field, state.edits.value);
  }
  state.staleFields.value = new Set(state.stale.keys());
}

/** 第 upTo 次修改及以前的都已保存：它们改过的字段不再灰显 */
export function settleStale(state: DraftState, upTo: number): void {
  for (const [field, edit] of state.stale) {
    if (edit <= upTo) {
      state.stale.delete(field);
    }
  }
  state.staleFields.value = new Set(state.stale.keys());
}

/** 换上服务端的草稿（加载、载入最新）：丢掉本地修改 */
export function resetDraft(state: DraftState, draft: DraftOut, etag: string | undefined): void {
  state.generation += 1;
  state.graph.value = draft.graph;
  state.meta.value = toMeta(draft, etag);
  state.savedEdits.value = state.edits.value;
  state.stale.clear();
  state.staleFields.value = new Set();
  state.shown.value = null;
  state.rejected = null;
  state.unsupported.value = false;
  state.saveStatus.value = 'idle';
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** 两份 JSON 的内容是否一样：对象不看键的顺序 */
export function sameJson(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) {
    return true;
  }
  if (Array.isArray(a) || Array.isArray(b)) {
    return (
      Array.isArray(a) &&
      Array.isArray(b) &&
      a.length === b.length &&
      a.every((item, index) => sameJson(item, b[index]))
    );
  }
  if (!isRecord(a) || !isRecord(b)) {
    return false;
  }
  const keys = Object.keys(a);
  return (
    keys.length === Object.keys(b).length &&
    keys.every((key) => Object.hasOwn(b, key) && sameJson(a[key], b[key]))
  );
}
