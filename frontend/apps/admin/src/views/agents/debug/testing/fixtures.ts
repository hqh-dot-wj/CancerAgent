/**
 * 调试面板测试用的样例数据（只给 *.test.ts 用）：智能体、开始节点的输入、接口错误、运行和步骤。
 */
import { ProblemExtensionsError } from '@agent-platform/api-client';
import type { AgentOut } from '@/api/agents';
import type { DebugRunListItem, RunOut, RunStepOut } from '@/api/agentRuns';
import type { CursorPage } from '@/composables/useCursorList';
import { sampleGraph } from '@/testing/draftEditor';
import type { AgentKind, FieldDecl, Graph } from '@/workflow/dsl/types';

const CREATED_AT = '2026-12-22T02:00:00Z';
/** 样例运行的读数：耗时 3.2 秒、输入 1,024 tokens、输出 256 tokens、花费 0.012 元 */
export const SAMPLE_ELAPSED_MS = 3200;
export const SAMPLE_INPUT_TOKENS = 1024;
export const SAMPLE_OUTPUT_TOKENS = 256;
export const SAMPLE_COST = 0.012;
const SAMPLE_NODE_EXECUTIONS = 3;
const SAMPLE_STEP_MS = 1200;

export function agentOf(kind: AgentKind, actions: string[] = ['view', 'edit']): AgentOut {
  return {
    id: 'a1',
    name: kind === 'chat' ? '客服助手' : '摘要',
    kind,
    description: '',
    created_at: CREATED_AT,
    updated_at: CREATED_AT,
    current_version: null,
    draft_revision: 1,
    draft_updated_at: CREATED_AT,
    draft_updated_by: null,
    has_unpublished_changes: true,
    owner_id: 'u-me',
    my_actions: actions,
  };
}

export function field(
  name: string,
  type: FieldDecl['type'],
  extra: Partial<FieldDecl> = {},
): FieldDecl {
  return {
    name,
    type,
    label: '',
    description: '',
    required: false,
    default: null,
    options: [],
    max_length: null,
    ...extra,
  };
}

/** 默认图（sampleGraph），开始节点换成给定的输入 */
export function graphWith(kind: AgentKind, inputs: FieldDecl[]): Graph {
  const graph = sampleGraph(kind);
  return {
    ...graph,
    nodes: (graph.nodes ?? []).map((node) =>
      node.type === 'start' ? { ...node, config: { inputs } } : node,
    ),
  };
}

/** requestWithMeta 抛的接口错误：extensions 是 problem 的扩展成员（如 GRAPH_INVALID 的 issues） */
export function problem(
  status: number,
  code: string,
  detail?: string,
  extensions: Record<string, unknown> = {},
): ProblemExtensionsError {
  return new ProblemExtensionsError(
    { type: 'about:blank', title: code, status, code, detail },
    extensions,
  );
}

export function runOut(overrides: Partial<RunOut> = {}): RunOut {
  return {
    id: 'r1',
    agent_id: 'a1',
    agent_version_id: null,
    kind: 'chat',
    debug: true,
    debug_session_id: 's1',
    mode: 'full',
    node_id: null,
    base_run_id: null,
    status: 'succeeded',
    inputs: {},
    answer: null,
    outputs: null,
    error: null,
    pending: [],
    created_at: CREATED_AT,
    created_by: 'u-me',
    started_at: CREATED_AT,
    ended_at: CREATED_AT,
    elapsed_ms: SAMPLE_ELAPSED_MS,
    usage: {
      input_tokens: SAMPLE_INPUT_TOKENS,
      output_tokens: SAMPLE_OUTPUT_TOKENS,
      cost_cny: SAMPLE_COST,
      active_ms: SAMPLE_ELAPSED_MS,
      node_executions: SAMPLE_NODE_EXECUTIONS,
    },
    ...overrides,
  };
}

export function stepOut(overrides: Partial<RunStepOut> = {}): RunStepOut {
  return {
    id: 'st1',
    node_id: 'agent',
    node_type: 'agent',
    status: 'succeeded',
    attempt: 1,
    parent_step_id: null,
    iteration_index: null,
    started_at: CREATED_AT,
    ended_at: CREATED_AT,
    elapsed_ms: SAMPLE_STEP_MS,
    tokens: { input: SAMPLE_INPUT_TOKENS, output: SAMPLE_OUTPUT_TOKENS },
    input_preview: { query: '退货怎么办理？' },
    output_preview: { text: '七天内可以退货' },
    error: null,
    ...overrides,
  };
}

export function listItem(overrides: Partial<DebugRunListItem> = {}): DebugRunListItem {
  return {
    id: 'r1',
    debug_session_id: 's1',
    mode: 'full',
    node_id: null,
    base_run_id: null,
    status: 'succeeded',
    created_at: CREATED_AT,
    elapsed_ms: SAMPLE_ELAPSED_MS,
    usage: runOut().usage,
    ...overrides,
  };
}

export function pageOf<T>(items: T[]): CursorPage<T> {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}
