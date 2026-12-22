import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import openapiText from '../../../../../../../docs/api/openapi.json?raw';
import { findByText, flush, typeInto, unmountAll } from '@/testing';
import {
  allDisabled,
  chainGraph,
  changeNumber,
  fieldError,
  inputOf,
  lastCall,
  mountNode,
  stubLayout,
  typeTemplate,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, Issue, NodeConfigOf, NodeOf } from '@/workflow/dsl/types';
import { humanInputSpec } from '.';
import HumanInputCard from './HumanInputCard.vue';
import {
  HUMAN_INPUT_ACTION_LABEL_MAX_LENGTH,
  HUMAN_INPUT_ACTIONS_MAX,
  HUMAN_INPUT_FIELDS_MAX,
  HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES,
  HUMAN_INPUT_TIMEOUT_MAX_MINUTES,
  HUMAN_INPUT_TITLE_MAX_LENGTH,
  type HumanInputAction,
  newHumanField,
} from './humanInput';
import HumanInputPanel from './HumanInputPanel.vue';

vi.mock('@/workflow/canvas/OutletRow.vue', async () => {
  const { defineComponent, h } = await import('vue');
  return {
    default: defineComponent({
      name: 'OutletRowStub',
      props: { outletId: { type: String, required: true } },
      setup(props, { slots }) {
        return () =>
          h('div', { class: 'outlet-row', 'data-outlet': props.outletId }, slots.default?.());
      },
    }),
  };
});

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

type HumanInputConfig = NodeConfigOf<'human_input'>;

interface SchemaProps {
  properties: Record<string, { maxItems?: number; maxLength?: number; maximum?: number }>;
}
const schemas = (
  JSON.parse(openapiText) as { components: { schemas: Record<string, SchemaProps> } }
).components.schemas;

const NODE_ID = 'human_1';
const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };
const APPROVE: HumanInputAction = { id: 'action_1', label: '同意', style: 'primary' };
const REJECT: HumanInputAction = { id: 'action_2', label: '', style: 'danger' };
const WAIT_MINUTES = 60;

function humanNode(config: Partial<HumanInputConfig> = {}): NodeOf<'human_input'> {
  const base = humanInputSpec.defaultConfig({ kind: 'task' });
  return { id: NODE_ID, type: 'human_input', title: '', config: { ...base, ...config } };
}

function op(path: (string | number)[], value: unknown) {
  return { type: 'node.config', nodeId: NODE_ID, path, value };
}

function setupPanel(node: NodeOf<'human_input'>, extra: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const graph = chainGraph('task', [START, node]);
  const mounted = mountNode(HumanInputPanel, { graph, node, disabled: false, onApply, ...extra });
  return { ...mounted, onApply };
}

function buttonsLabeled(label: string): HTMLButtonElement[] {
  return [...document.querySelectorAll<HTMLButtonElement>(`button[aria-label="${label}"]`)];
}

function buttonWith(text: string): HTMLButtonElement {
  return findByText(text, 'button') as HTMLButtonElement;
}

describe('human input node', () => {
  beforeAll(() => {
    stubLayout();
  });

  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('bounds match the DSL schema', () => {
    const config = schemas.HumanInputConfig?.properties ?? {};
    const action = schemas.HumanInputAction?.properties ?? {};
    expect(config.title?.maxLength).toBe(HUMAN_INPUT_TITLE_MAX_LENGTH);
    expect(config.fields?.maxItems).toBe(HUMAN_INPUT_FIELDS_MAX);
    expect(config.actions?.maxItems).toBe(HUMAN_INPUT_ACTIONS_MAX);
    expect(config.timeout_minutes?.maximum).toBe(HUMAN_INPUT_TIMEOUT_MAX_MINUTES);
    expect(action.label?.maxLength).toBe(HUMAN_INPUT_ACTION_LABEL_MAX_LENGTH);
  });

  it('card lists one row per button in order, then the timeout', async () => {
    const node = humanNode({ title: '审批', actions: [APPROVE, REJECT] });
    const { root } = mountNode(HumanInputCard, { node, kind: 'task' });
    await flush();
    expect(root.querySelector('.human-input-card__title')?.textContent).toBe('审批');
    const rows = [...root.querySelectorAll('.outlet-row')];
    expect(rows.map((row) => row.getAttribute('data-outlet'))).toEqual([
      'action_1',
      'action_2',
      'timeout',
    ]);
    expect(rows.map((row) => row.textContent?.trim())).toEqual(['同意', 'action_2', '超时']);
  });

  it('panel edits the title and the content', async () => {
    const { onApply } = setupPanel(humanNode({ actions: [APPROVE] }));
    await flush();
    typeInto(inputOf('标题')!, '请审批');
    expect(lastCall(onApply)).toEqual(op(['title'], '请审批'));
    typeTemplate(NODE_ID, '/config/content', '金额：');
    expect(lastCall(onApply)).toEqual(op(['content'], '金额：'));
  });

  it('adds a button with a fresh outlet id and edits its label and style', async () => {
    const { onApply } = setupPanel(humanNode({ actions: [APPROVE] }));
    await flush();
    buttonWith('添加按钮').click();
    expect(lastCall(onApply)).toEqual(
      op(['actions'], [APPROVE, { id: 'action_2', label: '', style: 'default' }]),
    );
    typeInto(inputOf('按钮名称')!, '通过');
    expect(lastCall(onApply)).toEqual(op(['actions', 0, 'label'], '通过'));
  });

  it('keeps at least one button and at most five', async () => {
    const one = setupPanel(humanNode({ actions: [APPROVE] }));
    await flush();
    expect(buttonsLabeled('删除').map((button) => button.disabled)).toEqual([true]);
    unmountAll();
    const five = Array.from({ length: HUMAN_INPUT_ACTIONS_MAX }, (_, index) => ({
      ...APPROVE,
      id: `action_${index + 1}`,
    }));
    const { onApply } = setupPanel(humanNode({ actions: five }));
    await flush();
    expect(buttonWith('添加按钮').disabled).toBe(true);
    buttonsLabeled('删除')[1]?.click();
    expect(lastCall(onApply)).toEqual(
      op(
        ['actions'],
        five.filter((_, index) => index !== 1),
      ),
    );
    expect(one.onApply).not.toHaveBeenCalled();
  });

  it('adds form fields and takes a variable or constant default', async () => {
    const field = newHumanField('reason', 'string');
    const { onApply } = setupPanel(humanNode({ actions: [APPROVE], fields: [field] }));
    await flush();
    buttonWith('添加').click();
    expect(lastCall(onApply)).toEqual(
      op(['fields'], [field, expect.objectContaining({ name: 'field_1', type: 'string' })]),
    );
    typeInto(inputOf('默认值')!, '太贵');
    expect(lastCall(onApply)).toEqual(op(['fields', 0, 'default'], { value: '太贵' }));
  });

  it('marks a form field named action as reserved', async () => {
    const field = newHumanField('action', 'string');
    setupPanel(humanNode({ actions: [APPROVE], fields: [field] }));
    await vi.waitFor(() => {
      expect(fieldError(NODE_ID, '/config/fields/0/name')).toBe('保留名');
    });
  });

  it('wait minutes go back to the default when cleared', async () => {
    const { onApply, props } = setupPanel(humanNode({ actions: [APPROVE] }));
    await flush();
    changeNumber('等待时长（分钟）', String(WAIT_MINUTES));
    expect(lastCall(onApply)).toEqual(op(['timeout_minutes'], WAIT_MINUTES));
    props.node = humanNode({ actions: [APPROVE], timeout_minutes: WAIT_MINUTES });
    await flush();
    changeNumber('等待时长（分钟）', '');
    expect(lastCall(onApply)).toEqual(op(['timeout_minutes'], HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES));
  });

  it('shows issues under their fields', async () => {
    const paths = [
      '/config/title',
      '/config/content',
      '/config/actions',
      '/config/actions/0/label',
      '/config/fields/0/label',
      '/config/timeout_minutes',
    ];
    const issue = (path: string): Issue => ({
      code: 'FIELD_REQUIRED',
      level: 'error',
      message: 'x',
      node_id: NODE_ID,
      path,
    });
    const node = humanNode({ actions: [APPROVE], fields: [newHumanField('reason', 'string')] });
    setupPanel(node, { issues: paths.map(issue) });
    await vi.waitFor(() => {
      expect(paths.map((path) => fieldError(NODE_ID, path))).toEqual(
        paths.map(() => '必填项未填写'),
      );
    });
  });

  it('shows a button id issue under its label', async () => {
    const issues: Issue[] = [
      {
        code: 'HANDLE_RESERVED',
        level: 'error',
        message: 'x',
        node_id: NODE_ID,
        path: '/config/actions/1/id',
        params: { name: 'timeout' },
      },
    ];
    const node = humanNode({ actions: [APPROVE, { ...REJECT, id: 'timeout', label: '驳回' }] });
    setupPanel(node, { issues });
    await vi.waitFor(() => {
      expect(fieldError(NODE_ID, '/config/actions/1/label')).toBe('不能用保留名：timeout');
    });
    expect(fieldError(NODE_ID, '/config/actions/0/label')).toBe('');
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const node = humanNode({ actions: [APPROVE, REJECT], fields: [newHumanField('a', 'string')] });
    const { root, onApply } = setupPanel(node, { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    changeNumber('等待时长（分钟）', String(WAIT_MINUTES));
    typeTemplate(NODE_ID, '/config/content', 'x');
    expect(onApply).not.toHaveBeenCalled();
  });
});
