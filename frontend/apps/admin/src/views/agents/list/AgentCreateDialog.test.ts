import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type AgentOut, createAgent } from '@/api/agents';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import AgentCreateDialog from './AgentCreateDialog.vue';

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  createAgent: vi.fn(),
}));

const CREATOR = { permissions: ['agent.create'] };
const INVISIBLE = '不能包含不可见字符或控制字符';
const created = { id: 'a-new', name: '客服助手', kind: 'chat' } as AgentOut;

function field(name: string): HTMLInputElement {
  return document.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
}

function errorUnder(name: string): string {
  const item = field(name).closest('.el-form-item');
  return item?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

function submitButton(): HTMLButtonElement | undefined {
  return findByText('新建智能体', '.el-dialog button') as HTMLButtonElement | undefined;
}

function open() {
  const onCreated = vi.fn();
  const mounted = mount(
    AgentCreateDialog,
    {
      modelValue: true,
      onCreated,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    CREATOR,
  );
  return { ...mounted, onCreated };
}

/** 每次请求带的 Idempotency-Key */
function keys(): unknown[] {
  return vi.mocked(createAgent).mock.calls.map((call) => call[1]);
}

describe('AgentCreateDialog', () => {
  beforeEach(() => {
    vi.mocked(createAgent).mockReset();
  });

  afterEach(unmountAll);

  it('needs a name, then creates with the chosen type and trimmed text', async () => {
    vi.mocked(createAgent).mockResolvedValue(created);
    const { onCreated, props } = open();
    await flush();
    expect(submitButton()?.disabled).toBe(true);
    expect(document.querySelector('.el-dialog')?.textContent).toContain('创建后不能修改');
    expect(document.querySelector<HTMLInputElement>('input[value="chat"]')?.checked).toBe(true);

    typeInto(field('name'), ' 客服助手 ');
    document.querySelector<HTMLInputElement>('input[name="kind"][value="task"]')?.click();
    typeInto(field('description'), ' 回答退货问题 ');
    await flush();
    submitButton()?.click();
    await flush();

    expect(createAgent).toHaveBeenCalledWith(
      { name: '客服助手', kind: 'task', description: '回答退货问题' },
      expect.stringMatching(/^[0-9a-f]{32}$/),
    );
    expect(onCreated).toHaveBeenCalledWith(created);
    expect(props.modelValue).toBe(false);
  });

  it('retries with the same Idempotency-Key and takes a new one when reopened', async () => {
    vi.mocked(createAgent)
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockRejectedValueOnce(
        new ProblemDetailError({
          type: 'about:blank',
          title: '重复请求正在处理中',
          status: 409,
          code: 'IDEMPOTENCY_IN_PROGRESS',
        }),
      )
      .mockResolvedValue(created);
    const { props } = open();
    await flush();
    typeInto(field('name'), '客服助手');
    await flush();

    submitButton()?.click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('网络连接失败'));
    submitButton()?.click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('重复请求正在处理中'));
    submitButton()?.click();
    await vi.waitFor(() => expect(props.modelValue).toBe(false));
    const [first, second, third] = keys();
    expect(first).toEqual(expect.any(String));
    expect(second).toBe(first);
    expect(third).toBe(first);

    props.modelValue = true;
    await flush();
    typeInto(field('name'), '另一个助手');
    await flush();
    submitButton()?.click();
    await vi.waitFor(() => expect(keys()).toHaveLength(4));
    expect(keys()[3]).not.toBe(first);
  });

  it('checks the name and the description before creating', async () => {
    open();
    await flush();
    typeInto(field('name'), '客服\u200b助手');
    typeInto(field('description'), '第一行\n第二行');
    await flush();
    submitButton()?.click();
    await vi.waitFor(() => expect(errorUnder('name')).toBe(INVISIBLE));
    expect(errorUnder('description')).toBe('');
    expect(createAgent).not.toHaveBeenCalled();

    typeInto(field('name'), '客服助手');
    await flush();
    expect(errorUnder('name')).toBe('');
  });
});
