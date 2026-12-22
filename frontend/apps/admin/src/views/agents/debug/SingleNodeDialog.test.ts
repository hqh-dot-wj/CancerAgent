import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cancelRun, createDebugRun, getRunVariables, type RunVariablesOut } from '@/api/agentRuns';
import { getNodeRefs, type NodeRefsOut } from '@/api/agents';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import {
  type FakeDraftEditor,
  fakeDraftEditor,
  provideFakeEditor,
  sampleGraph,
} from '@/testing/draftEditor';
import { createRunBridge, type RunBridge } from '@/workflow/canvas/runBridge';
import type { Graph } from '@/workflow/dsl/types';
import DebugPanel from './DebugPanel.vue';
import { lastStream, resetFakeStreams } from './testing/fakeRunStream';
import { agentOf, problem } from './testing/fixtures';
import { withRunBridge } from './testing/runBridgeHost';

vi.mock('@/api/agentRuns', async (original) => ({
  ...(await original<typeof import('@/api/agentRuns')>()),
  createDebugRun: vi.fn(),
  cancelRun: vi.fn(),
  getRunVariables: vi.fn(),
  listRunSteps: vi.fn(),
}));

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  getNodeRefs: vi.fn(),
}));

vi.mock('@agent-platform/chat-ui', async (original) =>
  (await import('./testing/fakeRunStream')).withFakeStream(await original()),
);

const t = i18n.global.t;

const REFS: NodeRefsOut = {
  revision: 1,
  refs: [
    { ref: 'sys.user_id', type: 'string', source: 'sys' },
    { ref: 'start.input', type: 'string', source: 'start' },
    { ref: 'conv.count', type: 'number', source: 'conv' },
    { ref: 'kb_1.result', type: 'array[object]', source: 'node' },
    { ref: 'start.formal', type: 'boolean', source: 'start' },
    { ref: 'kb_1.meta', type: null, source: 'node' },
  ],
};

const POOL: RunVariablesOut = {
  sys: [{ name: 'user_id', type: 'string', value: 'u-me', truncated: false }],
  conv: [{ name: 'count', type: 'number', value: 3, truncated: false }],
  nodes: {
    start: [
      { name: 'input', type: 'string', value: '年假', truncated: false },
      { name: 'formal', type: 'boolean', value: true, truncated: false },
    ],
    kb_1: [
      { name: 'result', type: 'array[object]', value: [{ title: '制度' }], truncated: true },
      { name: 'meta', type: null, value: { a: 1 }, truncated: false },
    ],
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

function setup(): { bridge: RunBridge; editor: FakeDraftEditor } {
  const editor = fakeDraftEditor({ graph: graphWithKb() });
  const bridge = createRunBridge();
  mount(
    withRunBridge(DebugPanel, bridge),
    { agent: agentOf('task') },
    {},
    { provide: [provideFakeEditor(editor)] },
  );
  return { bridge, editor };
}

function dialog(): HTMLElement | null {
  return document.querySelector<HTMLElement>('.el-dialog');
}

function control<T extends HTMLElement = HTMLTextAreaElement>(name: string): T {
  const found = dialog()?.querySelector<T>(`[name="${name}"]`);
  if (!found) {
    throw new Error(`弹窗里没有 name=${name} 的控件`);
  }
  return found;
}

function errorUnder(name: string): string {
  const item = control(name).closest('.el-form-item');
  return item?.querySelector('.el-form-item__error')?.textContent.trim() ?? '';
}

function runButton(): HTMLButtonElement {
  const found = findByText(t('agentRuns.debug.run'), 'button', dialog() ?? document.body);
  if (!found) {
    throw new Error('弹窗里没有「运行」');
  }
  return found as HTMLButtonElement;
}

function messageText(): string {
  return document.querySelector('.el-message')?.textContent ?? '';
}

async function openTest(bridge: RunBridge): Promise<void> {
  bridge.testNode('agent');
  await vi.waitFor(() => expect(dialog()?.querySelector('[name="start.input"]')).toBeTruthy());
}

/** 先完整跑一次（r1），让会话里有已结束的运行 */
async function endFullRun(): Promise<void> {
  const input = document.querySelector<HTMLTextAreaElement>('.task-debug [name="input"]');
  typeInto(input as HTMLTextAreaElement, '年假');
  await flush();
  findByText(t('agentRuns.debug.run'))?.click();
  await flush();
  lastStream().push('run.end', { status: 'succeeded', outputs: { text: '摘要' }, elapsed_ms: 1 });
  await flush();
}

describe('single node dialog', () => {
  beforeEach(() => {
    resetFakeStreams();
    vi.mocked(getNodeRefs).mockResolvedValue(REFS);
    vi.mocked(getRunVariables).mockResolvedValue(POOL);
    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r1', debug_session_id: 's1' });
    vi.mocked(cancelRun).mockResolvedValue(undefined);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('saves the draft first and builds the form from the refs of the node', async () => {
    const { bridge, editor } = setup();
    const save = vi.spyOn(editor, 'flush');
    await flush();
    await openTest(bridge);

    expect(save).toHaveBeenCalledTimes(1);
    expect(save.mock.invocationCallOrder[0]).toBeLessThan(
      vi.mocked(getNodeRefs).mock.invocationCallOrder[0] ?? 0,
    );
    expect(getNodeRefs).toHaveBeenCalledWith('a1', 'agent', expect.any(AbortSignal));
    // 会话里还没有已结束的运行，不用先填
    expect(getRunVariables).not.toHaveBeenCalled();
    expect(dialog()?.querySelector('.el-dialog__title')?.textContent).toBe('试跑「智能体」');

    const labels = [...document.querySelectorAll('.single-node__label')].map(
      (node) => node.textContent,
    );
    // 系统变量由服务端算，不列
    expect(labels).toEqual([
      '开始 / input',
      '会话 / count',
      '制度库 / result',
      '开始 / formal',
      '制度库 / meta',
    ]);
    const types = [...document.querySelectorAll('.single-node__type')].map((node) =>
      node.textContent.trim(),
    );
    expect(types).toEqual(['文本', '数字', '对象列表', '布尔']);
    expect(control('start.input').tagName).toBe('TEXTAREA');
    expect(control('start.input').closest('.is-json')).toBeNull();
    expect(control('conv.count').closest('.el-input-number')).not.toBeNull();
    expect(control('start.formal').getAttribute('role')).toBe('switch');
    expect(control('kb_1.result').closest('.is-json')).not.toBeNull();
    expect(control('kb_1.meta').closest('.is-json')).not.toBeNull();
  });

  it('closes without asking when the draft cannot be saved', async () => {
    const { bridge, editor } = setup();
    vi.spyOn(editor, 'flush').mockResolvedValue(false);
    await flush();
    bridge.testNode('agent');
    await vi.waitFor(() => expect(messageText()).toBe(t('agentRuns.debug.notSaved')));
    expect(getNodeRefs).not.toHaveBeenCalled();
    await vi.waitFor(() => expect(dialog()).toBeNull());
  });

  it('fills in the values of the last ended run, except the truncated ones', async () => {
    const { bridge } = setup();
    await flush();
    await endFullRun();
    await openTest(bridge);

    expect(getRunVariables).toHaveBeenCalledWith('r1', expect.any(AbortSignal));
    expect(control('start.input').value).toBe('年假');
    expect(control<HTMLInputElement>('conv.count').value).toBe('3');
    expect(control('start.formal').getAttribute('aria-checked')).toBe('true');
    expect(control('kb_1.result').value).toBe('');
    expect(control('kb_1.meta').value).toBe('{\n  "a": 1\n}');
  });

  it('marks JSON that does not parse in place and keeps the run button off', async () => {
    const { bridge } = setup();
    await flush();
    await openTest(bridge);

    typeInto(control('kb_1.result'), '[{');
    await flush();
    await vi.waitFor(() =>
      expect(errorUnder('kb_1.result')).toBe(t('agentRuns.singleNode.invalidJson')),
    );
    expect(runButton().disabled).toBe(true);

    typeInto(control('kb_1.result'), '[]');
    await flush();
    await vi.waitFor(() => expect(errorUnder('kb_1.result')).toBe(''));
    expect(runButton().disabled).toBe(false);
  });

  it('runs the node with the filled values keyed by ref', async () => {
    const { bridge } = setup();
    await flush();
    await openTest(bridge);
    vi.mocked(createDebugRun).mockResolvedValue({ run_id: 'r2', debug_session_id: 's1' });

    typeInto(control('start.input'), '病假');
    const count = control<HTMLInputElement>('conv.count');
    typeInto(count, '5');
    count.dispatchEvent(new Event('change'));
    typeInto(control('kb_1.result'), '[{"title":"制度"}]');
    await flush();
    runButton().click();
    await flush();

    expect(createDebugRun).toHaveBeenCalledWith('a1', {
      draft_revision: 1,
      debug_session_id: null,
      mode: 'single_node',
      node_id: 'agent',
      // 没填的不带；开关总有值
      node_inputs: {
        'start.input': '病假',
        'conv.count': 5,
        'kb_1.result': [{ title: '制度' }],
        'start.formal': false,
      },
    });
    await vi.waitFor(() => expect(dialog()).toBeNull());
    expect(document.querySelector('.task-result__note')?.textContent).toBe('单节点「智能体」');
    expect(bridge.view.value?.runId).toBe('r2');

    // 只跑了一个节点，不能作「从这里运行」的基准
    lastStream().push('run.end', { status: 'succeeded', elapsed_ms: 1 });
    await flush();
    expect(bridge.canTest.value).toBe(true);
    expect(bridge.canRunFrom.value).toBe(false);
  });

  it('puts RUN_INPUT_INVALID under the field it names', async () => {
    const { bridge } = setup();
    await flush();
    await openTest(bridge);

    vi.mocked(createDebugRun).mockRejectedValueOnce(
      problem(400, 'RUN_INPUT_INVALID', 'conv.count 应为 number', { field: 'conv.count' }),
    );
    runButton().click();
    await vi.waitFor(() => expect(errorUnder('conv.count')).toBe('conv.count 应为 number'));
    expect(dialog()).not.toBeNull();

    // 改了这一项就清掉
    const count = control<HTMLInputElement>('conv.count');
    typeInto(count, '2');
    count.dispatchEvent(new Event('change'));
    await vi.waitFor(() => expect(errorUnder('conv.count')).toBe(''));

    // 不在表单里的键写在按钮旁边
    vi.mocked(createDebugRun).mockRejectedValueOnce(
      problem(400, 'RUN_INPUT_INVALID', 'x.y 不是这个节点用到的变量', { field: 'x.y' }),
    );
    runButton().click();
    await vi.waitFor(() =>
      expect(document.querySelector('.single-node__problem')?.textContent).toBe(
        'x.y 不是这个节点用到的变量',
      ),
    );
  });

  it('closes on errors that leave nothing to fill', async () => {
    const { bridge } = setup();
    await flush();
    await openTest(bridge);

    vi.mocked(createDebugRun).mockRejectedValueOnce(problem(400, 'DEBUG_NODE_INVALID'));
    runButton().click();
    await vi.waitFor(() => expect(messageText()).toBe(t('errors.DEBUG_NODE_INVALID')));
    await vi.waitFor(() => expect(dialog()).toBeNull());
  });

  it('closes when the node is no longer in the draft', async () => {
    const { bridge } = setup();
    vi.mocked(getNodeRefs).mockRejectedValue(problem(404, 'AGENT_NODE_NOT_FOUND'));
    await flush();
    bridge.testNode('agent');
    await vi.waitFor(() => expect(messageText()).toBe(t('errors.AGENT_NODE_NOT_FOUND')));
    await vi.waitFor(() => expect(dialog()).toBeNull());
  });

  it('saves again on 412 and hands a second one to the editor', async () => {
    const { bridge, editor } = setup();
    const save = vi.spyOn(editor, 'flush');
    const conflict = vi.spyOn(editor, 'reportConflict');
    await flush();
    await openTest(bridge);

    vi.mocked(createDebugRun)
      .mockRejectedValueOnce(problem(412, 'ETAG_MISMATCH'))
      .mockRejectedValueOnce(problem(412, 'ETAG_MISMATCH'));
    runButton().click();
    await vi.waitFor(() => expect(conflict).toHaveBeenCalledTimes(1));
    expect(createDebugRun).toHaveBeenCalledTimes(2);
    // 打开时一次，发起时每次各一次
    expect(save).toHaveBeenCalledTimes(3);
    await vi.waitFor(() => expect(dialog()).toBeNull());
  });
});
