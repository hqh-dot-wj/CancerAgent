/**
 * 组件测试用的草稿编辑器和样例图（只给 *.test.ts 用）。状态是普通的 ref，测试里直接改就能触发更新；
 * 方法什么都不做（flush 返回 true），要断言调用时用 vi.spyOn(editor, 'flush')。
 * 挂载时注入：mount(C, props, viewer, { provide: [provideFakeEditor(editor)] })。
 */
import { computed, type InjectionKey, ref, type Ref, shallowRef, type ShallowRef } from 'vue';
import type { LimitBounds } from '@/api/agents';
import type { AgentKind, Graph, Issue } from '@/workflow/dsl/types';
import {
  DRAFT_EDITOR_KEY,
  type DraftEditor,
  type DraftMeta,
  type SaveStatus,
} from '@/workflow/editor/context';

// 后端智能体节点的默认值（app/agent/dsl/nodes/agent.py）
const CHAT_HISTORY_TURNS = 6;
const MAX_STEPS = 8;
const MAX_TOOL_CALLS = 10;
const MAX_OUTPUT_TOKENS = 2000;
// 测试里平台对对话型的默认上限（backend/tests/helpers/agent_seed.py 的 TEST_LIMITS）
const DEFAULT_NODE_EXECUTIONS = 100;
const DEFAULT_TIMEOUT_SECONDS = 300;
const DEFAULT_RUN_TOKENS = 200_000;
const LIMIT_FACTOR = 2;

function bound(value: number) {
  return { default: value, max: value * LIMIT_FACTOR };
}

/** 和后端 limit_bounds(100, 300, 200000) 一致：上限是默认值的 2 倍 */
export const SAMPLE_LIMIT_BOUNDS: LimitBounds = {
  max_node_executions: bound(DEFAULT_NODE_EXECUTIONS),
  timeout_seconds: bound(DEFAULT_TIMEOUT_SECONDS),
  max_run_tokens: bound(DEFAULT_RUN_TOKENS),
};

function node(id: string, type: string, config: Record<string, unknown>) {
  return { id, type, title: '', parent_id: null, error_policy: null, config };
}

function agentConfig(kind: AgentKind) {
  const chat = kind === 'chat';
  return {
    harness: 'agent-loop/2',
    model: {
      model_or_route: null,
      params: { temperature: null, top_p: null, reasoning_effort: null },
    },
    fallback_models: [],
    system_prompt: '',
    query: chat ? '{{#start.query#}}' : '{{#start.input#}}',
    context: null,
    knowledge: null,
    tool_binding_ids: [],
    skill_binding_ids: [],
    agent_tools: [],
    history_turns: chat ? CHAT_HISTORY_TURNS : 0,
    limits: {
      max_steps: MAX_STEPS,
      max_tool_calls: MAX_TOOL_CALLS,
      max_output_tokens: MAX_OUTPUT_TOKENS,
    },
  };
}

const TASK_INPUT = {
  name: 'input',
  type: 'string',
  label: '',
  description: '',
  required: true,
  default: null,
  options: [],
  max_length: null,
};

/** 和后端 default_graph(kind) 一字不差：新建智能体时的简单形状 */
export function sampleGraph(kind: AgentKind = 'chat'): Graph {
  const chat = kind === 'chat';
  const last = chat
    ? node('answer', 'answer', { text: '{{#agent.text#}}' })
    : node('end', 'end', { outputs: [{ name: 'text', value: { ref: ['agent', 'text'] } }] });
  const graph = {
    dsl_version: 1,
    kind,
    conversation_variables: [],
    nodes: [
      node('start', 'start', { inputs: chat ? [] : [{ ...TASK_INPUT }] }),
      node('agent', 'agent', agentConfig(kind)),
      last,
    ],
    edges: [
      { source: 'start', source_handle: 'out', target: 'agent' },
      { source: 'agent', source_handle: 'out', target: last.id },
    ],
    limits: { max_node_executions: null, timeout_seconds: null, max_run_tokens: null },
    layout: {},
  };
  return graph as Graph;
}

export function sampleDraftMeta(overrides: Partial<DraftMeta> = {}): DraftMeta {
  return {
    revision: 1,
    etag: '"draft-1"',
    shape: 'simple',
    issues: [],
    hasUnpublishedChanges: true,
    limitBounds: SAMPLE_LIMIT_BOUNDS,
    ...overrides,
  };
}

export interface FakeDraftEditorInit {
  /** 默认 sampleGraph('chat')；传 null 表示还没加载完 */
  graph?: Graph | null;
  /** 默认 sampleDraftMeta() */
  meta?: DraftMeta | null;
  readonly?: boolean;
}

/** 状态可写的假编辑器 */
export interface FakeDraftEditor extends DraftEditor {
  readonly graph: ShallowRef<Graph | null>;
  readonly meta: ShallowRef<DraftMeta | null>;
  /** 改它来切换只读 */
  readonly readonlyFlag: Ref<boolean>;
  readonly saveStatus: Ref<SaveStatus>;
  readonly dirty: Ref<boolean>;
  readonly focusRequest: ShallowRef<Issue | null>;
}

export function fakeDraftEditor(init: FakeDraftEditorInit = {}): FakeDraftEditor {
  const graph = shallowRef(init.graph === undefined ? sampleGraph('chat') : init.graph);
  const meta = shallowRef(init.meta === undefined ? sampleDraftMeta() : init.meta);
  const readonlyFlag = ref(init.readonly ?? false);
  const shown = shallowRef<readonly Issue[] | null>(null);
  const focusRequest = shallowRef<Issue | null>(null);
  const issueListOpen = ref(false);
  return {
    graph,
    meta,
    readonlyFlag,
    loading: ref(false),
    readonly: computed(() => readonlyFlag.value),
    dirty: ref(false),
    saveStatus: ref<SaveStatus>('idle'),
    canUndo: ref(false),
    canRedo: ref(false),
    issues: computed(() => shown.value ?? meta.value?.issues ?? []),
    staleFields: shallowRef<ReadonlySet<string>>(new Set()),
    issueListOpen,
    focusRequest,
    apply: () => undefined,
    flush: () => Promise.resolve(true),
    undo: () => undefined,
    redo: () => undefined,
    reload: () => Promise.resolve(),
    reportConflict: () => undefined,
    showIssues: (issues) => {
      shown.value = issues;
      issueListOpen.value = true;
    },
    requestFocus: (issue) => {
      focusRequest.value = issue;
    },
    clearFocus: () => {
      focusRequest.value = null;
    },
  };
}

/** mount 的 provide 选项里的一项 */
export function provideFakeEditor(
  editor: DraftEditor,
): readonly [InjectionKey<DraftEditor>, DraftEditor] {
  return [DRAFT_EDITOR_KEY, editor];
}
