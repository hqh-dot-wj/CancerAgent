import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ToolBindingOut } from '@/api/toolBindings';
import { findByText, flush, unmountAll } from '@/testing';
import {
  agentTools,
  binding,
  buttonIn,
  lastDialog,
  usableTool,
  withTools,
} from '@/views/agents/bindings/bindingsTesting';
import { SKILL_INSTRUCTION_MAX_LENGTH } from '@/workflow/controls/bounds';
import { newFieldDecl } from '@/workflow/controls/fieldDecl';
import {
  allDisabled,
  chainGraph,
  changeNumber,
  choose,
  fieldError,
  inputOf,
  lastCall,
  mountNode,
  openVariables,
  pickVariable,
  stubLayout,
  typeTemplate,
  usableModel,
  variableNames,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, Issue, NodeConfigOf, NodeOf } from '@/workflow/dsl/types';
import { skillSpec } from '.';
import SkillCard from './SkillCard.vue';
import SkillPanel from './SkillPanel.vue';

// 技能节点（store-v1.md 11.1、12.3）；默认配置、出口、输出和后端的对照在 dsl/fixtures.test.ts

const listToolBindings = vi.fn();
const listUsableTools = vi.fn();
const createToolBinding = vi.fn();
const listUsableModels = vi.fn();

vi.mock('@/api/toolBindings', async (original) => ({
  ...(await original<typeof import('@/api/toolBindings')>()),
  listToolBindings: (...args: unknown[]) => listToolBindings(...args),
  listUsableTools: (...args: unknown[]) => listUsableTools(...args),
  createToolBinding: (...args: unknown[]) => createToolBinding(...args),
  listToolOperations: vi.fn().mockResolvedValue([]),
  listHttpCredentials: vi.fn().mockResolvedValue([]),
}));

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: vi.fn().mockResolvedValue([]),
}));

type SkillConfig = NodeConfigOf<'skill'>;

const NODE_ID = 'skill_1';
const START: AnyNode = {
  id: 'start',
  type: 'start',
  title: '',
  config: { inputs: [newFieldDecl('topic', 'string')] },
};
/** 上游的智能体用能带技能的运行框架：多一个 files 输出 */
const WRITER = {
  id: 'agent_1',
  type: 'agent',
  title: '写稿',
  config: { harness: 'agent-loop/2' },
} as AnyNode;
const MODEL: SkillConfig['model'] = { model_or_route: 'both', params: {} };
const SCHEMA: SkillConfig['output_schema'] = { fields: [newFieldDecl('title', 'string')] };

function skillBinding(
  id: string,
  name: string,
  status: ToolBindingOut['tool']['status'] = 'enabled',
): ToolBindingOut {
  return binding(id, { tool: { ...binding(id).tool, name, status, type: 'skill' } });
}

const PUBLISH = skillBinding('sk1', '作品发布');
const OLD = skillBinding('sk2', '旧周报', 'disabled');
const BAD = skillBinding('sk3', '坏包', 'revoked');
const ORDERS = binding('b1', { tool: { ...binding('b1').tool, name: '订单' } });

function skillNode(config: Partial<SkillConfig> = {}): NodeOf<'skill'> {
  const base = skillSpec.defaultConfig({ kind: 'task' });
  return { id: NODE_ID, type: 'skill', title: '', config: { ...base, ...config } };
}

interface PanelOptions extends Record<string, unknown> {
  canEdit?: boolean;
}

function setupPanel(node: NodeOf<'skill'>, { canEdit = true, ...extra }: PanelOptions = {}) {
  const onApply = vi.fn();
  const graph = chainGraph('task', [START, WRITER, node]);
  const panel = withTools(SkillPanel, agentTools(canEdit));
  const mounted = mountNode(panel, { graph, node, disabled: false, onApply, ...extra });
  return { ...mounted, onApply };
}

function op(path: (string | number)[], value: unknown) {
  return { type: 'node.config', nodeId: NODE_ID, path, value };
}

/** 下拉里的项和它能不能选 */
function skillOptions(): [string, boolean][] {
  const list = document.getElementById(inputOf('技能')?.getAttribute('aria-controls') ?? '');
  return [...(list?.querySelectorAll('.el-select-dropdown__item') ?? [])].map((item) => [
    item.textContent?.trim() ?? '',
    !item.classList.contains('is-disabled'),
  ]);
}

/** 「添加技能」弹窗里选第一个。弹窗里也有一个叫「技能」的下拉，nodeTesting 的 choose 只找得到面板上的 */
async function pickInDialog(): Promise<void> {
  const picker = lastDialog().querySelector<HTMLInputElement>('input[aria-label="技能"]')!;
  picker.closest('.el-select')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
  await flush();
  const list = document.getElementById(picker.getAttribute('aria-controls') ?? '');
  list?.querySelector<HTMLElement>('.el-select-dropdown__item')?.click();
  await flush();
}

function modelOptions(): string[] {
  const list = document.getElementById(inputOf('模型')?.getAttribute('aria-controls') ?? '');
  return [...(list?.querySelectorAll('.el-select-dropdown__item') ?? [])].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

function structuredSwitch(): HTMLInputElement | null {
  return inputOf('结构化输出');
}

function withCapabilities(id: string, capabilities: string[]) {
  return { ...usableModel(id), capabilities };
}

describe('skill node', () => {
  beforeEach(() => {
    stubLayout();
    listToolBindings.mockResolvedValue([ORDERS, PUBLISH, OLD, BAD]);
    listUsableTools.mockResolvedValue({
      items: [usableTool('t9', { type: 'skill', name: '周报' })],
      next_cursor: null,
    });
    listUsableModels.mockResolvedValue([
      withCapabilities('plain', ['text']),
      withCapabilities('tools', ['tool_call']),
      withCapabilities('both', ['tool_call', 'json_schema']),
    ]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('card shows the skill and the model', async () => {
    const node = skillNode({ skill_binding_id: 'sk1', model: MODEL });
    const { root } = mountNode(withTools(SkillCard, agentTools()), { node, kind: 'chat' });
    await vi.waitFor(() => {
      expect(root.querySelector('.skill-card__name')?.textContent).toBe('作品发布');
      expect(root.querySelector('.model-summary')?.textContent).toBe('名both');
    });
  });

  it('card is empty before anything is picked, and leaves out a name it cannot know', async () => {
    const blank = mountNode(withTools(SkillCard, agentTools()), {
      node: skillNode(),
      kind: 'chat',
    });
    await flush();
    expect(blank.root.textContent?.trim()).toBe('');
    unmountAll();
    // 只读查看历史版本时没有绑定列表
    const node = skillNode({ skill_binding_id: 'sk1', model: MODEL });
    const { root } = mountNode(SkillCard, { node, kind: 'chat' });
    await vi.waitFor(() => expect(root.textContent?.trim()).toBe('名both'));
  });

  it('picks a skill among the skill bindings, marking what cannot be used', async () => {
    const { onApply } = setupPanel(skillNode());
    await flush();
    await choose('技能', '坏包已吊销');
    expect(onApply).not.toHaveBeenCalled();
    expect(skillOptions()).toEqual([
      ['作品发布', true],
      ['旧周报已停用', false],
      ['坏包已吊销', false],
    ]);
    await choose('技能', '作品发布');
    expect(lastCall(onApply)).toEqual(op(['skill_binding_id'], 'sk1'));
  });

  it('still shows a skill that was uninstalled, or a binding that is not a skill', async () => {
    const { props } = setupPanel(skillNode({ skill_binding_id: 'gone' }));
    await vi.waitFor(() => expect(skillOptions()).toContainEqual(['gone已删除', true]));
    props.node = skillNode({ skill_binding_id: 'b1' });
    await flush();
    expect(skillOptions()[0]).toEqual(['订单', true]);
    expect(skillOptions()).toHaveLength(4);
    expect(buttonIn(document.body, '添加技能')).toBeDefined();
    expect(buttonIn(document.body, '编辑')).toBeUndefined();
  });

  it('adds a skill in place and selects it when nothing was selected', async () => {
    createToolBinding.mockResolvedValue(skillBinding('sk9', '周报'));
    const { onApply } = setupPanel(skillNode());
    await vi.waitFor(() => expect(buttonIn(document.body, '添加技能')).toBeDefined());
    expect(buttonIn(document.body, '编辑')).toBeUndefined();
    buttonIn(document.body, '添加技能')?.click();
    await vi.waitFor(() => expect(listUsableTools).toHaveBeenCalled());
    expect(listUsableTools.mock.calls[0]?.[0]).toMatchObject({ type: 'skill' });
    await flush();
    await pickInDialog();
    buttonIn(lastDialog(), '保存')?.click();
    await vi.waitFor(() => expect(lastCall(onApply)).toEqual(op(['skill_binding_id'], 'sk9')));
    expect(skillOptions()).toContainEqual(['周报', true]);
  });

  it('edits the selected binding, only for those who can edit the agent', async () => {
    setupPanel(skillNode({ skill_binding_id: 'sk1' }));
    await vi.waitFor(() => expect(buttonIn(document.body, '编辑')).toBeDefined());
    buttonIn(document.body, '编辑')?.click();
    await flush();
    expect(lastDialog().textContent).toContain('编辑技能');
    expect(lastDialog().textContent).toContain('作品发布');
    unmountAll();
    setupPanel(skillNode({ skill_binding_id: 'sk1' }), { canEdit: false });
    await flush();
    expect(buttonIn(document.body, '添加技能')).toBeUndefined();
    expect(buttonIn(document.body, '编辑')).toBeUndefined();
  });

  it('edits the model, the instructions, the files and the limits at their DSL paths', async () => {
    const { onApply } = setupPanel(skillNode());
    await flush();
    await choose('模型', '名tools · m-tools');
    expect(lastCall(onApply)).toEqual(op(['model', 'model_or_route'], 'tools'));
    typeTemplate(NODE_ID, '/config/instruction', '写周报');
    expect(lastCall(onApply)).toEqual(op(['instruction'], '写周报'));
    // 只列文件：开始节点的 topic、智能体的 text 都不在里面
    expect(variableNames(await openVariables(NODE_ID, '/config/files'))).toEqual(['files']);
    await pickVariable(NODE_ID, '/config/files', 'files');
    expect(lastCall(onApply)).toEqual(op(['files'], { ref: ['agent_1', 'files'] }));
    changeNumber('最大步数', '6');
    expect(lastCall(onApply)).toEqual(op(['limits', 'max_steps'], 6));
    expect(inputOf('最多工具调用')?.value).toBe('20');
    changeNumber('最多工具调用', '30');
    expect(lastCall(onApply)).toEqual(op(['limits', 'max_tool_calls'], 30));
    changeNumber('最大输出 token', '500');
    expect(lastCall(onApply)).toEqual(op(['limits', 'max_output_tokens'], 500));
    expect(inputOf('备用模型')).toBeNull();
  });

  it('does not take instructions past the limit', async () => {
    const { onApply } = setupPanel(skillNode());
    await flush();
    typeTemplate(NODE_ID, '/config/instruction', 'x'.repeat(SKILL_INSTRUCTION_MAX_LENGTH + 1));
    expect(onApply).not.toHaveBeenCalled();
  });

  it('structured output narrows the models, and comes back as declared', async () => {
    const { props, onApply } = setupPanel(skillNode({ output_schema: SCHEMA }));
    await flush();
    expect(modelOptions()).toEqual(['名both · m-both']);
    findByText('添加', 'button')?.click();
    expect(lastCall(onApply)).toEqual(
      op(
        ['output_schema', 'fields'],
        [newFieldDecl('title', 'string'), newFieldDecl('field_1', 'string')],
      ),
    );
    structuredSwitch()?.click();
    expect(lastCall(onApply)).toEqual(op(['output_schema'], null));
    props.node = skillNode();
    await flush();
    expect(modelOptions()).toEqual(['名tools · m-tools', '名both · m-both']);
    expect(findByText('添加', 'button')).toBeUndefined();
    structuredSwitch()?.click();
    expect(lastCall(onApply)).toEqual(op(['output_schema'], SCHEMA));
  });

  it('shows issues under their fields', async () => {
    const issue = (path: string, code: Issue['code'] = 'FIELD_REQUIRED'): Issue => ({
      code,
      level: 'error',
      message: 'x',
      node_id: NODE_ID,
      path,
    });
    const required = [
      '/config/model/model_or_route',
      '/config/instruction',
      '/config/files',
      '/config/limits/max_steps',
      '/config/output_schema/fields',
    ];
    const issues = [
      issue('/config/skill_binding_id', 'SKILL_BINDING_INVALID'),
      ...required.map((path) => issue(path)),
    ];
    setupPanel(skillNode({ skill_binding_id: 'b1', output_schema: { fields: [] } }), { issues });
    await vi.waitFor(() => {
      expect(fieldError(NODE_ID, '/config/skill_binding_id')).toBe('选的绑定不是技能');
      expect(required.map((path) => fieldError(NODE_ID, path))).toEqual(
        required.map(() => '必填项未填写'),
      );
    });
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const node = skillNode({ skill_binding_id: 'sk1', model: MODEL, output_schema: SCHEMA });
    const { root, onApply } = setupPanel(node, { disabled: true });
    await vi.waitFor(() => expect(buttonIn(root, '编辑')).toBeDefined());
    expect(allDisabled(root)).toBe(true);
    await choose('技能', '作品发布');
    structuredSwitch()?.click();
    changeNumber('最大步数', '6');
    expect(onApply).not.toHaveBeenCalled();
  });
});
