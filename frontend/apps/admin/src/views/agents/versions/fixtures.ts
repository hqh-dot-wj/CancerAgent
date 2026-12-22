/**
 * 发布弹窗、版本页签、历史版本查看、版本对比的测试共用的数据（只给 *.test.ts 用）。
 * 别的组的组件换成替身：IssueListStub.ts、SimpleFormStub.ts、WorkflowCanvasStub.ts。
 */
import {
  type MetaResponse,
  type ProblemDetail,
  ProblemExtensionsError,
} from '@agent-platform/api-client';
import type { AgentOut, AgentVersionDetailOut, AgentVersionOut, DraftOut } from '@/api/agents';
import type { CursorPage } from '@/composables/useCursorList';
import { SAMPLE_LIMIT_BOUNDS, sampleGraph } from '@/testing/draftEditor';
import type {
  AnyNode,
  Graph,
  GraphShape,
  Issue,
  IssueCode,
  IssueLevel,
} from '@/workflow/dsl/types';

/** 所有者：全部动作 */
export const OWNER = [
  'view',
  'use',
  'edit',
  'publish',
  'grant',
  'transfer',
  'delete',
  'logs',
  'api_key',
];
/** 授了 edit 的人：能改草稿、发布、回滚 */
export const EDITOR = ['view', 'use', 'edit', 'publish'];
export const VIEWER = ['view'];

export const PUBLISHER = { id: 'u-alice', username: 'alice', display_name: '爱丽丝' };

const AT = '2026-12-22T02:00:00Z';

export function agentOf(actions: string[], overrides: Partial<AgentOut> = {}): AgentOut {
  return {
    id: 'a1',
    name: '客服助手',
    description: '',
    kind: 'chat',
    owner_id: 'u-me',
    created_at: AT,
    updated_at: AT,
    current_version: null,
    draft_revision: 1,
    draft_updated_at: AT,
    draft_updated_by: null,
    has_unpublished_changes: true,
    my_actions: actions,
    ...overrides,
  };
}

export function versionOf(
  version: number,
  overrides: Partial<AgentVersionOut> = {},
): AgentVersionOut {
  return {
    id: `ver-${version}`,
    version,
    note: '',
    graph_hash: `hash-${version}`,
    published_by: PUBLISHER,
    published_at: AT,
    is_current: false,
    ...overrides,
  };
}

/** 智能体上的当前版本摘要 */
export function briefOf(version: AgentVersionOut): NonNullable<AgentOut['current_version']> {
  return { id: version.id, version: version.version, published_at: version.published_at };
}

/** 版本详情：默认是任务型的简单形状，和草稿（对话型）区分得开 */
export function detailOf(
  version: AgentVersionOut,
  shape: GraphShape = 'simple',
  graph: Graph = sampleGraph('task'),
): AgentVersionDetailOut {
  return { ...version, graph, shape };
}

/** 覆盖草稿的响应 */
export function draftOf(revision: number): MetaResponse<DraftOut> {
  const data: DraftOut = {
    graph: sampleGraph(),
    revision,
    shape: 'simple',
    issues: [],
    has_unpublished_changes: false,
    limit_bounds: SAMPLE_LIMIT_BOUNDS,
  };
  return { data, etag: `"draft-${revision}"` };
}

export function pageOf<T>(items: T[]): CursorPage<T> {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

export function issueOf(code: IssueCode, level: IssueLevel = 'error'): Issue {
  return { code, level, node_id: 'agent', path: null, message: code, params: {}, edge: null };
}

/** 深拷贝一份图再改：样例图里的对象不会被别的用例改到 */
export function editGraph(base: Graph, change: (graph: Graph) => void): Graph {
  const copy = JSON.parse(JSON.stringify(base)) as Graph;
  change(copy);
  return copy;
}

export function nodeIn(graph: Graph, id: string): AnyNode {
  const node = graph.nodes?.find((item) => item.id === id);
  if (!node) {
    throw new Error(`图里没有节点 ${id}`);
  }
  return node;
}

/** 节点的 config，当普通对象改 */
export function configOf(graph: Graph, id: string): Record<string, unknown> {
  return nodeIn(graph, id).config as Record<string, unknown>;
}

/** requestWithMeta 抛的错误；GRAPH_INVALID 的问题放在 extensions.issues */
export function problemOf(
  status: number,
  code: string,
  extensions: Record<string, unknown> = {},
): ProblemExtensionsError {
  const problem: ProblemDetail = { type: 'about:blank', title: code, status, code };
  return new ProblemExtensionsError(problem, extensions);
}
