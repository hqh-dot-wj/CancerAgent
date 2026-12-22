import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { type Component, defineComponent, h, onMounted, ref, shallowRef } from 'vue';
import { flush, mount, unmountAll } from '@/testing';
import { fakeDraftEditor, provideFakeEditor, sampleGraph } from '@/testing/draftEditor';
import type { AgentKind, Graph, Issue } from '@/workflow/dsl/types';
import { issueKey } from '@/workflow/editor/issues';
import SimpleForm from './SimpleForm.vue';
import type { AgentKnowledge } from './simpleShape';

const listKnowledgeBases = vi.fn();

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  listKnowledgeBases: (...args: unknown[]) => listKnowledgeBases(...args),
  getKnowledgeBase: () => Promise.reject(new Error('404')),
}));

type FormInstance = InstanceType<typeof SimpleForm>;

/** 拿到表单实例，调 focusField */
const forms: { current?: FormInstance } = {};

const Host = defineComponent({
  inheritAttrs: false,
  setup(_, { attrs }) {
    const form = ref<FormInstance>();
    onMounted(() => {
      forms.current = form.value;
    });
    return () => h(SimpleForm as Component, { ...attrs, ref: form });
  },
});

const KNOWLEDGE: AgentKnowledge = {
  kb_ids: [],
  query: '',
  options: { rerank: true },
  no_hit_policy: { mode: 'fixed_reply', text: '' },
};

function stubLayout(): void {
  const empty = { x: 0, y: 0, width: 0, height: 0, top: 0, right: 0, bottom: 0, left: 0 };
  Range.prototype.getBoundingClientRect = () => ({ ...empty, toJSON: () => empty });
  Range.prototype.getClientRects = () =>
    Object.assign([], { item: () => null }) as unknown as DOMRectList;
}

function graphWith(kind: AgentKind, agent: Record<string, unknown> = {}): Graph {
  const graph = sampleGraph(kind);
  const nodes = graph.nodes?.map((node) =>
    node.id === 'agent' ? { ...node, config: { ...node.config, ...agent } } : node,
  );
  return { ...graph, nodes } as Graph;
}

function issue(path: string | null, extra: Partial<Issue> = {}): Issue {
  return {
    code: 'FIELD_INVALID',
    level: 'error',
    message: 'invalid',
    node_id: 'agent',
    path,
    ...extra,
  };
}

function field(path: string, node = 'agent'): HTMLElement | null {
  return document.querySelector<HTMLElement>(
    `[data-issue-node="${node}"][data-issue-path="${path}"]`,
  );
}

function fieldError(path: string): string {
  return field(path)?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

function topIssues(): string[] {
  return [...document.querySelectorAll('.simple-form__issue')].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

function openCollapses(): string[] {
  return [...document.querySelectorAll('.el-collapse-item.is-active')].map(
    (item) => item.getAttribute('data-collapse') ?? '',
  );
}

describe('SimpleForm issues', () => {
  beforeAll(stubLayout);

  beforeEach(() => {
    listKnowledgeBases.mockResolvedValue({ items: [], next_cursor: null });
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('shows each issue under its field, graph limits included, and the rest at the top', async () => {
    const issues = [
      issue('/config/model/model_or_route', { code: 'FIELD_REQUIRED' }),
      issue('/config/system_prompt', { level: 'warning' }),
      issue('/limits/timeout_seconds', { node_id: null }),
      issue('/config/model/params/reasoning_effort'),
      issue(null, { code: 'START_MISSING', node_id: null }),
      issue('/config/text', { node_id: 'answer', code: 'REF_NOT_FOUND', params: { ref: 'x.y' } }),
    ];
    mount(Host, { graph: graphWith('chat'), issues });
    await vi.waitFor(() => {
      expect(fieldError('/config/model/model_or_route')).toBe('必填项未填写');
    });
    expect(fieldError('/config/system_prompt')).toBe('填写的值不合法');
    expect(field('/config/system_prompt')?.classList.contains('is-warning')).toBe(true);
    // 图上的 limits 没有节点 id，字段的根元素上写空串
    const limit = field('/limits/timeout_seconds', '');
    expect(limit?.querySelector('.el-form-item__error')?.textContent?.trim()).toBe(
      '填写的值不合法',
    );
    expect(topIssues()).toEqual(['填写的值不合法', '缺少开始节点', '引用的变量不存在：x.y']);
  });

  it('greys out issues of fields changed since the last save', async () => {
    const stale = new Set([issueKey('agent', '/config/model/model_or_route')]);
    const editor = { ...fakeDraftEditor(), staleFields: shallowRef<ReadonlySet<string>>(stale) };
    mount(
      Host,
      { graph: graphWith('chat'), issues: [issue('/config/model/model_or_route')] },
      {},
      { provide: [provideFakeEditor(editor)] },
    );
    await vi.waitFor(() => {
      expect(fieldError('/config/model/model_or_route')).toBe('填写的值不合法');
    });
    expect(field('/config/model/model_or_route')?.classList.contains('is-stale')).toBe(true);
  });

  it('focuses a field, opening the collapse it is in', async () => {
    mount(Host, { graph: graphWith('chat', { knowledge: KNOWLEDGE }) });
    await flush();
    expect(openCollapses()).toEqual([]);
    expect(forms.current?.focusField('agent', '/config/limits/max_steps')).toBe(true);
    await flush();
    expect(openCollapses()).toEqual(['advanced']);
    expect(document.activeElement?.getAttribute('aria-label')).toBe('最大步数');
    expect(forms.current?.focusField('agent', '/config/knowledge/options/top_n')).toBe(true);
    await flush();
    expect(openCollapses()).toEqual(['retrievalOptions', 'advanced']);
    expect(document.activeElement?.getAttribute('aria-label')).toBe('返回条数');
  });

  it('finds graph limits and the closest enclosing field, but not fields it does not have', async () => {
    mount(Host, { graph: graphWith('chat') });
    await flush();
    expect(forms.current?.focusField(null, '/limits/timeout_seconds')).toBe(true);
    expect(forms.current?.focusField('start', '/config/inputs/0/name')).toBe(true);
    expect(forms.current?.focusField('agent', '/config/tool_binding_ids')).toBe(false);
    expect(forms.current?.focusField('answer', '/config/text')).toBe(false);
    expect(forms.current?.focusField('agent', null)).toBe(false);
  });
});
