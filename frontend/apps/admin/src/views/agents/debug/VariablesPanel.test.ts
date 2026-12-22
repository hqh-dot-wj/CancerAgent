import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cancelRun, createDebugRun, getRunVariables, type RunVariablesOut } from '@/api/agentRuns';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import { fakeDraftEditor, provideFakeEditor, sampleGraph } from '@/testing/draftEditor';
import type { Graph } from '@/workflow/dsl/types';
import DebugPanel from './DebugPanel.vue';
import { lastStream, resetFakeStreams } from './testing/fakeRunStream';
import { agentOf } from './testing/fixtures';
import VariablesPanel from './VariablesPanel.vue';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  createDebugRun: vi.fn(),
  cancelRun: vi.fn(),
  getRunVariables: vi.fn(),
}));

vi.mock('@agent-platform/chat-ui', async (original) =>
  (await import('./testing/fakeRunStream')).withFakeStream(await original()),
);

const t = i18n.global.t;
const LONG_LINES = 8;
const LONG_TEXT = Array.from({ length: LONG_LINES }, (_, index) => `第 ${index + 1} 条`).join('\n');

const POOL: RunVariablesOut = {
  sys: [{ name: 'user_id', type: 'string', value: 'u-me', truncated: false }],
  conv: [],
  nodes: {
    start: [{ name: 'input', type: 'string', value: '年假', truncated: false }],
    agent: [{ name: 'text', type: 'string', value: LONG_TEXT, truncated: false }],
    kb_1: [{ name: 'result', type: 'array[object]', value: [{ title: '制度' }], truncated: true }],
    gone: [{ name: 'flag', type: null, value: true, truncated: false }],
  },
};

/** 任务型的默认图，加一个叫「制度库」的知识检索节点 */
function graphWithKb(): Graph {
  const graph = sampleGraph('task');
  const kb = {
    id: 'kb_1',
    type: 'knowledge_retrieval',
    title: '制度库',
    parent_id: null,
    error_policy: null,
    config: {},
  };
  return { ...graph, nodes: [...(graph.nodes ?? []), kb] } as Graph;
}

function mountPanel(status: string | null = 'running') {
  return mount(VariablesPanel, { runId: 'r1' as string | null, status, graph: graphWithKb() });
}

/** 调试面板里对话、任务那一页（切到变量、历史时隐藏） */
function mainView(): HTMLElement | null {
  return document.querySelector<HTMLElement>('.task-debug')?.closest('.debug-panel__body') ?? null;
}

function groupTitles(): string[] {
  return [...document.querySelectorAll('.variables-panel__title')].map((node) => node.textContent);
}

function item(name: string): HTMLElement {
  const found = [...document.querySelectorAll<HTMLElement>('.variable-item')].find(
    (node) => node.querySelector('.variable-item__name')?.textContent === name,
  );
  if (!found) {
    throw new Error(`没有变量 ${name}`);
  }
  return found;
}

function tagsOf(name: string): string[] {
  return [...item(name).querySelectorAll('.el-tag')].map((node) => node.textContent.trim());
}

function valueOf(name: string): string {
  return item(name).querySelector('pre')?.textContent ?? '';
}

describe('variables panel', () => {
  beforeEach(() => {
    resetFakeStreams();
    vi.mocked(getRunVariables).mockResolvedValue(POOL);
    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r1', debug_session_id: 's1' });
    vi.mocked(cancelRun).mockResolvedValue(undefined);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('says so before there is a run', async () => {
    mount(VariablesPanel, { runId: null, status: null, graph: null });
    await flush();
    expect(document.body.textContent).toContain(t('agentRuns.variables.empty'));
    expect(getRunVariables).not.toHaveBeenCalled();
  });

  it('waits for the run to end, then groups the pool by system, conversation and node', async () => {
    const { props } = mountPanel();
    await flush();
    // 变量池在结束、暂停时才存下
    expect(getRunVariables).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain(t('agentRuns.variables.empty'));

    props.status = 'succeeded';
    await vi.waitFor(() => expect(groupTitles()).toHaveLength(5));
    expect(getRunVariables).toHaveBeenCalledWith('r1', expect.any(AbortSignal));
    // 会话变量为空的组不列；节点名取草稿里的 title、类型名，已不在草稿里的写 id
    expect(groupTitles()).toEqual(['系统', '开始', '智能体', '制度库', 'gone']);
    expect(tagsOf('input')).toEqual(['文本']);
    expect(valueOf('input')).toBe('年假');
    expect(tagsOf('result')).toEqual(['对象列表', t('agentRuns.variables.truncated')]);
    expect(valueOf('result')).toBe(JSON.stringify([{ title: '制度' }], null, 2));
    // 推不出类型的不标类型
    expect(tagsOf('flag')).toEqual([]);
    expect(valueOf('flag')).toBe('true');
  });

  it('folds long values and expands them in place', async () => {
    mountPanel('failed');
    await vi.waitFor(() => expect(groupTitles()).not.toHaveLength(0));

    expect(valueOf('text')).toBe(`${LONG_TEXT.split('\n').slice(0, -2).join('\n')}…`);
    findByText(t('agentRuns.variables.expand'), 'button', item('text'))?.click();
    await flush();
    expect(valueOf('text')).toBe(LONG_TEXT);
    findByText(t('agentRuns.variables.collapse'), 'button', item('text'))?.click();
    await flush();
    expect(valueOf('text').endsWith('…')).toBe(true);
    // 短的不折叠
    expect(findByText(t('agentRuns.variables.expand'), 'button', item('input'))).toBeUndefined();
  });

  it('fetches again when a paused run ends, and for another run', async () => {
    const { props } = mountPanel('paused');
    await vi.waitFor(() => expect(getRunVariables).toHaveBeenCalledTimes(1));

    props.status = 'running';
    await flush();
    expect(getRunVariables).toHaveBeenCalledTimes(1);
    props.status = 'cancelled';
    await vi.waitFor(() => expect(getRunVariables).toHaveBeenCalledTimes(2));

    props.runId = 'r2';
    await vi.waitFor(() => expect(getRunVariables).toHaveBeenCalledTimes(3));
    expect(getRunVariables).toHaveBeenLastCalledWith('r2', expect.any(AbortSignal));
  });

  it('opens from the debug panel bar with the latest run of the session', async () => {
    const editor = fakeDraftEditor({ graph: sampleGraph('task') });
    mount(DebugPanel, { agent: agentOf('task') }, {}, { provide: [provideFakeEditor(editor)] });
    await flush();
    typeInto(document.querySelector('[name="input"]') as HTMLTextAreaElement, '年假');
    await flush();
    findByText(t('agentRuns.debug.run'))?.click();
    await flush();

    const toggle = findByText(t('agentRuns.debug.variables'));
    toggle?.click();
    await flush();
    expect(toggle?.getAttribute('aria-pressed')).toBe('true');
    expect(document.querySelector('.variables-panel')).not.toBeNull();
    expect(mainView()?.style.display).toBe('none');
    expect(getRunVariables).not.toHaveBeenCalled();

    // 结束时拉
    lastStream().push('run.end', { status: 'succeeded', outputs: { text: '摘要' }, elapsed_ms: 1 });
    await vi.waitFor(() =>
      expect(getRunVariables).toHaveBeenCalledWith('r1', expect.any(AbortSignal)),
    );

    // 再点一次回到任务页
    toggle?.click();
    await flush();
    expect(document.querySelector('.variables-panel')).toBeNull();
    expect(mainView()?.style.display).toBe('');
  });
});
