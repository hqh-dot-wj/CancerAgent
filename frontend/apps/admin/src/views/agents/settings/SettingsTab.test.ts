import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type AgentOut, updateAgent } from '@/api/agents';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import SettingsTab from './SettingsTab.vue';

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  updateAgent: vi.fn(),
}));

const EDITOR = ['edit', 'publish', 'use', 'view'];
const INVISIBLE = '不能包含不可见字符或控制字符';

function agent(overrides: Partial<AgentOut> = {}): AgentOut {
  return {
    id: 'a1',
    name: '客服助手',
    description: '回答退货问题',
    kind: 'task',
    my_actions: EDITOR,
    ...overrides,
  } as AgentOut;
}

function input(name: string): HTMLInputElement {
  return document.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
}

function errorUnder(name: string): string {
  const item = input(name).closest('.el-form-item');
  return item?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

function saveButton(): HTMLButtonElement | undefined {
  return findByText('保存') as HTMLButtonElement | undefined;
}

function open(current = agent()) {
  const onChanged = vi.fn();
  const mounted = mount(SettingsTab, { agent: current, onChanged });
  return { ...mounted, onChanged };
}

describe('AgentSettingsTab', () => {
  beforeEach(() => {
    vi.mocked(updateAgent).mockImplementation(async (_id, body) =>
      agent(body as Partial<AgentOut>),
    );
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('shows the type read-only and saves nothing until a field changes', async () => {
    const { root } = open();
    await flush();
    expect(input('name').value).toBe('客服助手');
    expect(input('description').value).toBe('回答退货问题');
    expect(root.textContent).toContain('任务型');
    expect(root.querySelector('input[name="kind"]')).toBeNull();
    expect(saveButton()?.disabled).toBe(true);

    typeInto(input('name'), ' 客服助手 ');
    await flush();
    expect(saveButton()?.disabled).toBe(true);
  });

  it('submits only the fields that changed', async () => {
    const { onChanged } = open();
    await flush();
    typeInto(input('description'), '');
    await flush();
    saveButton()?.click();
    await flush();
    expect(updateAgent).toHaveBeenLastCalledWith('a1', { description: '' });
    expect(onChanged).toHaveBeenCalledTimes(1);
    expect(document.body.textContent).toContain('已保存');

    typeInto(input('name'), ' 售后助手 ');
    await flush();
    saveButton()?.click();
    await flush();
    expect(updateAgent).toHaveBeenLastCalledWith('a1', { name: '售后助手' });
  });

  it('checks the name before saving and needs one', async () => {
    open();
    await flush();
    typeInto(input('name'), '');
    await flush();
    expect(saveButton()?.disabled).toBe(true);

    typeInto(input('name'), '客服\u200b助手');
    await flush();
    saveButton()?.click();
    await vi.waitFor(() => expect(errorUnder('name')).toBe(INVISIBLE));
    expect(updateAgent).not.toHaveBeenCalled();
  });

  it('follows a refreshed agent unless there are unsaved changes', async () => {
    const { props } = open();
    await flush();
    props.agent = agent({ name: '售后助手' });
    await flush();
    expect(input('name').value).toBe('售后助手');

    typeInto(input('description'), '只答售后');
    await flush();
    props.agent = agent({ name: '另一个名字' });
    await flush();
    expect(input('name').value).toBe('售后助手');
    expect(input('description').value).toBe('只答售后');
  });
});
