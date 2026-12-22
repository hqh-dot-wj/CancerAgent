import { EditorView } from '@codemirror/view';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { type Component, defineComponent, h } from 'vue';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import type { UsableModelOut } from '@/api/modelHub';
import { provideTargetCatalog } from '@/components/model';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { sampleGraph } from '@/testing/draftEditor';
import { newFieldDecl } from '@/workflow/controls/fieldDecl';
import type { AgentKind, Graph } from '@/workflow/dsl/types';
import SimpleForm from './SimpleForm.vue';
import type { AgentKnowledge } from './simpleShape';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();
const listKnowledgeBases = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  listKnowledgeBases: (...args: unknown[]) => listKnowledgeBases(...args),
  getKnowledgeBase: () => Promise.reject(new Error('404')),
}));

/** 详情页的写法：页面提供使用权目录 */
const Host = defineComponent({
  inheritAttrs: false,
  setup(_, { attrs }) {
    provideTargetCatalog();
    return () => h(SimpleForm as Component, attrs);
  },
});

const KNOWLEDGE: AgentKnowledge = {
  kb_ids: ['kb-1'],
  query: '',
  options: { rerank: true },
  no_hit_policy: { mode: 'fixed_reply', text: '没找到' },
};

/** jsdom 没有排版：CodeMirror 量尺寸时要用到 Range 的这两个方法 */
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

function setup(graph: Graph) {
  const onApply = vi.fn();
  const mounted = mount(Host, { graph, onApply });
  return { ...mounted, onApply };
}

function field(path: string, node = 'agent'): HTMLElement | null {
  return document.querySelector<HTMLElement>(
    `[data-issue-node="${node}"][data-issue-path="${path}"]`,
  );
}

function input(label: string): HTMLInputElement | null {
  return document.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`);
}

async function choose(label: string, option: string): Promise<void> {
  const select = input(label);
  select?.closest('.el-select')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
  await flush();
  const list = document.getElementById(select?.getAttribute('aria-controls') ?? '');
  const items = [...(list?.querySelectorAll<HTMLElement>('.el-select-dropdown__item') ?? [])];
  items.find((item) => item.textContent?.trim() === option)?.click();
  await flush();
}

function typeTemplate(path: string, text: string): void {
  const dom = field(path)?.querySelector<HTMLElement>('.cm-editor');
  const view = dom ? EditorView.findFromDOM(dom) : null;
  view?.dispatch({ changes: { from: 0, insert: text }, userEvent: 'input.type' });
}

function changeNumber(label: string, value: string): void {
  const target = input(label);
  typeInto(target!, value);
  target?.dispatchEvent(new Event('change', { bubbles: true }));
}

function titles(): string[] {
  return [...document.querySelectorAll('.simple-form__title, .el-collapse-item__header')].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

function lastOp(onApply: ReturnType<typeof vi.fn>): unknown {
  return onApply.mock.calls.at(-1)?.[0];
}

describe('SimpleForm', () => {
  beforeAll(stubLayout);

  beforeEach(() => {
    const plain = { id: 'plain', category: 'llm', status: 'enabled', capabilities: ['text'] };
    listUsableModels.mockResolvedValue([
      { ...plain, display_name: '名plain', model_name: 'm-plain' } as UsableModelOut,
    ]);
    listUsableRoutes.mockResolvedValue([]);
    const kb = { id: 'kb-1', name: '制度', status: 'active', my_actions: ['view', 'use'] };
    listKnowledgeBases.mockResolvedValue({ items: [kb as KnowledgeBaseOut], next_cursor: null });
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('groups the fields by kind; chat puts the user message under advanced', async () => {
    setup(graphWith('chat'));
    await flush();
    expect(titles()).toEqual([
      '模型',
      '提示词',
      '知识库',
      '智能体工具',
      '输入字段',
      '对话',
      '高级',
    ]);
    expect(field('/config/query')?.closest('[data-collapse="advanced"]')).not.toBeNull();
    unmountAll();
    setup(graphWith('task'));
    await flush();
    expect(titles()).toEqual(['模型', '提示词', '知识库', '智能体工具', '输入字段', '高级']);
    expect(field('/config/query')?.closest('[data-collapse="advanced"]')).toBeNull();
    expect(field('/config/history_turns')).toBeNull();
  });

  it('writes the model and the prompts at their DSL paths', async () => {
    const { onApply } = setup(graphWith('task'));
    await flush();
    await choose('模型', '名plain · m-plain');
    expect(lastOp(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'agent',
      path: ['model', 'model_or_route'],
      value: 'plain',
    });
    typeTemplate('/config/system_prompt', '你是客服。');
    expect(lastOp(onApply)).toMatchObject({ path: ['system_prompt'], value: '你是客服。' });
    typeTemplate('/config/query', '处理：');
    expect(lastOp(onApply)).toMatchObject({ path: ['query'], value: '处理：{{#start.input#}}' });
  });

  it('builds the knowledge block on the first base', async () => {
    const { onApply } = setup(graphWith('chat'));
    await flush();
    expect(field('/config/knowledge/no_hit_policy/mode')).toBeNull();
    await choose('知识库', '制度');
    expect(lastOp(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'agent',
      path: ['knowledge'],
      value: {
        kb_ids: ['kb-1'],
        query: '',
        options: { rerank: true },
        no_hit_policy: { mode: 'fixed_reply', text: '' },
      },
    });
  });

  it('edits the no-hit policy, the fixed reply and the retrieval query', async () => {
    const { onApply } = setup(graphWith('chat', { knowledge: KNOWLEDGE }));
    await flush();
    findByText('模型直接回答', '.el-radio')?.click();
    await flush();
    expect(lastOp(onApply)).toMatchObject({
      path: ['knowledge', 'no_hit_policy'],
      value: { mode: 'allow_model' },
    });
    const reply = field('/config/knowledge/no_hit_policy/text')?.querySelector('textarea');
    typeInto(reply!, '请联系人工');
    expect(lastOp(onApply)).toMatchObject({
      path: ['knowledge', 'no_hit_policy', 'text'],
      value: '请联系人工',
    });
    typeTemplate('/config/knowledge/query', '制度 ');
    expect(lastOp(onApply)).toMatchObject({ path: ['knowledge', 'query'], value: '制度 ' });
  });

  it('writes history turns, start inputs, agent limits and run limits', async () => {
    const { onApply } = setup(graphWith('chat'));
    await flush();
    changeNumber('带上最近几轮', '3');
    await flush();
    expect(lastOp(onApply)).toMatchObject({ nodeId: 'agent', path: ['history_turns'], value: 3 });
    // 「智能体工具」一组也有「添加」：按字段找输入字段的那个
    findByText('添加', 'button', field('/config/inputs', 'start') ?? undefined)?.click();
    expect(lastOp(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'start',
      path: ['inputs'],
      value: [newFieldDecl('input_1', 'string')],
    });
    changeNumber('最大步数', '4');
    await flush();
    expect(lastOp(onApply)).toMatchObject({ path: ['limits', 'max_steps'], value: 4 });
    changeNumber('最长时间（秒）', '120');
    await flush();
    expect(lastOp(onApply)).toEqual({ type: 'graph.limits', name: 'timeout_seconds', value: 120 });
  });
});

describe('SimpleForm read only (version viewer)', () => {
  beforeAll(stubLayout);

  beforeEach(() => {
    listKnowledgeBases.mockResolvedValue({ items: [], next_cursor: null });
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('renders with only graph and disabled, no editor, and nothing can be edited', async () => {
    const graph = graphWith('task', {
      knowledge: KNOWLEDGE,
      model: { model_or_route: 'x', params: {} },
    });
    const onApply = vi.fn();
    const { root } = mount(SimpleForm, { graph, disabled: true, onApply });
    await flush();
    const controls = [...root.querySelectorAll<HTMLInputElement>('input, textarea, button')];
    expect(controls.length).toBeGreaterThan(0);
    expect(controls.filter((control) => !control.disabled)).toEqual([]);
    const editors = [...root.querySelectorAll('.cm-content')];
    expect(editors).toHaveLength(3);
    expect(editors.every((item) => item.getAttribute('contenteditable') === 'false')).toBe(true);
    expect(root.querySelector('.template-editor__insert')).toBeNull();
    expect(root.querySelector('.simple-form__issues')).toBeNull();
    expect(input('最长时间（秒）')?.placeholder).toBe('');
  });
});
