import { ProblemDetailError, problemCode, problemIssues } from '@agent-platform/api-client';
import { type DraftOut, saveDraft } from '@/api/agents';
import { showProblem } from '@/api/problem';
import type { Graph, Issue } from '../dsl/types';
import { type DraftState, sameJson, settleStale, toMeta } from './draftState';

/**
 * 保存草稿（admin-agent-v1.md 第 3.2 节）：PUT …/draft 带 If-Match。
 * - 同一时间只有一个请求；请求期间又有修改，等它回来再存最新的；
 * - 成功后更新 meta、staleFields；请求发出后本地没再改过，就换成响应里的图，和服务端一字不差；
 * - 412 交给冲突对话框；400 GRAPH_INVALID 显示问题，这张图不再自动重发；
 *   DSL_VERSION_UNSUPPORTED、AGENT_KIND_MISMATCH 提示错误码文案，编辑器转为只读；
 * - 404 AGENT_NOT_FOUND：智能体已被删除（多半是刚在这里删的，正要跳回列表），不提示、不再保存；
 * - 其余失败（网络、5xx）只把 saveStatus 置为 failed，之后再有修改时自动再试。
 */

const HTTP_PRECONDITION_FAILED = 412;
const ETAG_MISMATCH = 'ETAG_MISMATCH';
const GRAPH_INVALID = 'GRAPH_INVALID';
const AGENT_NOT_FOUND = 'AGENT_NOT_FOUND';
/** 草稿本身这里处理不了的错误码：不会在正常操作里出现 */
export const UNSUPPORTED_DRAFT_CODES: ReadonlySet<string> = new Set([
  'DSL_VERSION_UNSUPPORTED',
  'AGENT_KIND_MISMATCH',
]);

export interface SaverHooks {
  /** 没有 edit，或草稿转成了只读 */
  readonly(): boolean;
  /** 冲突对话框开着：等用户选，不再自动存 */
  conflicted(): boolean;
  /** 412：草稿已被别人（或另一个标签页）保存过 */
  onConflict(): void;
  /** 400 GRAPH_INVALID 带的问题 */
  onRejected(issues: readonly Issue[]): void;
}

export interface DraftSaver {
  /** 等正在发的请求结束；还有没保存的修改、而且能存时，存最新的图 */
  save(): Promise<void>;
  /** 一直存到和服务端一致：保存失败、冲突或不能存时为 false */
  flush(): Promise<boolean>;
  /** 用 etag 强行保存本地的图（冲突时的「仍然保存」）：成功为 null，失败返回错误 */
  overwrite(etag: string): Promise<unknown>;
  /** 等正在发的请求结束 */
  settle(): Promise<void>;
}

/** 412 ETAG_MISMATCH：草稿或 draft_revision 不是最新的 */
export function isConflict(error: unknown): boolean {
  return (
    problemCode(error) === ETAG_MISMATCH ||
    (error instanceof ProblemDetailError && error.problem.status === HTTP_PRECONDITION_FAILED)
  );
}

function onSaved(state: DraftState, draft: DraftOut, etag: string | undefined, sent: number): void {
  state.meta.value = toMeta(draft, etag ?? state.meta.value?.etag);
  state.savedEdits.value = sent;
  state.shown.value = null;
  state.rejected = null;
  settleStale(state, sent);
  if (state.edits.value !== sent) {
    // 请求期间又改过：留着本地的图，等下一次保存
    return;
  }
  if (!sameJson(state.graph.value, draft.graph)) {
    state.graph.value = draft.graph;
  }
  state.saveStatus.value = 'saved';
}

function onFailed(state: DraftState, hooks: SaverHooks, error: unknown, graph: Graph): void {
  state.saveStatus.value = 'failed';
  const code = problemCode(error);
  if (code === AGENT_NOT_FOUND) {
    state.gone.value = true;
  } else if (isConflict(error)) {
    hooks.onConflict();
  } else if (code !== undefined && UNSUPPORTED_DRAFT_CODES.has(code)) {
    state.unsupported.value = true;
    showProblem(error);
  } else if (code === GRAPH_INVALID) {
    state.rejected = graph;
    hooks.onRejected(problemIssues(error));
  }
}

/** 发一次保存：成功为 null，失败返回错误；发出后重新加载过的，回来的结果丢掉 */
async function send(
  state: DraftState,
  hooks: SaverHooks,
  graph: Graph,
  etag: string,
): Promise<unknown> {
  const sent = state.edits.value;
  const generation = state.generation;
  state.saveStatus.value = 'saving';
  try {
    const { data, etag: next } = await saveDraft(state.agentId, graph, etag);
    if (generation === state.generation) {
      onSaved(state, data, next, sent);
    }
    return null;
  } catch (error) {
    if (generation === state.generation) {
      onFailed(state, hooks, error, graph);
    }
    return error;
  }
}

export function createDraftSaver(state: DraftState, hooks: SaverHooks): DraftSaver {
  let inFlight: Promise<unknown> | null = null;

  function start(graph: Graph, etag: string): Promise<unknown> {
    const request = send(state, hooks, graph, etag).finally(() => {
      inFlight = null;
    });
    inFlight = request;
    return request;
  }

  async function settle(): Promise<void> {
    while (inFlight) {
      await inFlight;
    }
  }

  /** 现在能自动保存的图；没有修改、只读（含已删除）、冲突中、或这张图被拒过时为 null */
  function pendingGraph(): Graph | null {
    const graph = state.graph.value;
    const blocked = hooks.readonly() || hooks.conflicted() || graph === state.rejected;
    return state.dirty.value && !blocked ? graph : null;
  }

  async function save(): Promise<void> {
    await settle();
    const graph = pendingGraph();
    const meta = state.meta.value;
    if (graph && meta) {
      await start(graph, meta.etag);
    }
  }

  async function flush(): Promise<boolean> {
    await settle();
    for (let graph = pendingGraph(); graph; graph = pendingGraph()) {
      const error = await start(graph, state.meta.value?.etag ?? '');
      if (error !== null) {
        return false;
      }
      // 请求期间计时器可能又发了一次，等它结束再看还有没有没存的
      await settle();
    }
    return !state.dirty.value && !hooks.conflicted();
  }

  async function overwrite(etag: string): Promise<unknown> {
    await settle();
    const graph = state.graph.value;
    return graph ? start(graph, etag) : null;
  }

  return { save, flush, overwrite, settle };
}
