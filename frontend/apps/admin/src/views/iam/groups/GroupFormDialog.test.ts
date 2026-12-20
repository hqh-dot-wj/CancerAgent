import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createGroup, type GroupOut, updateGroup } from '@/api/groups';
import GroupFormDialog from './GroupFormDialog.vue';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';

vi.mock('@/api/groups', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/groups')>()),
  createGroup: vi.fn(),
  updateGroup: vi.fn(),
}));

// 上级选择器换成替身：显示收到的值和排除项，两个按钮分别「清空」和「选研发中心」
vi.mock('@/components/iam/GroupTreeSelect.vue', async () => {
  const { defineComponent, h } = await import('vue');
  return {
    default: defineComponent({
      name: 'GroupTreeSelect',
      props: {
        modelValue: { type: Array, required: true },
        excludeSubtreeOf: { type: Array, default: () => [] },
        placeholder: { type: String, default: '' },
      },
      emits: ['update:modelValue'],
      setup(props, { emit }) {
        return () =>
          h(
            'div',
            {
              class: 'tree-select-stub',
              'data-value': JSON.stringify(props.modelValue),
              'data-exclude': JSON.stringify(props.excludeSubtreeOf),
              'data-placeholder': props.placeholder,
            },
            [
              h(
                'button',
                { type: 'button', onClick: () => emit('update:modelValue', []) },
                'clear',
              ),
              h(
                'button',
                { type: 'button', onClick: () => emit('update:modelValue', ['rd']) },
                'rd',
              ),
            ],
          );
      },
    }),
  };
});

const MANAGER = { permissions: ['iam.group.manage'] };
const rd: GroupOut = {
  id: 'rd',
  name: '研发中心',
  parent_id: null,
  sort_order: 0,
  member_count: 0,
};
const platform: GroupOut = {
  id: 'platform',
  name: '平台部',
  parent_id: 'rd',
  sort_order: 2,
  member_count: 1,
};

function nameInput(): HTMLInputElement {
  return document.querySelector<HTMLInputElement>('input[name="name"]') as HTMLInputElement;
}

function stub(): HTMLElement {
  return document.querySelector<HTMLElement>('.tree-select-stub') as HTMLElement;
}

function open(extra: { group?: GroupOut; parentId?: string } = {}) {
  const onSaved = vi.fn();
  const mounted = mount(
    GroupFormDialog,
    {
      modelValue: true,
      groups: [rd, platform],
      ...extra,
      onSaved,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    MANAGER,
  );
  return { ...mounted, onSaved };
}

describe('GroupFormDialog', () => {
  beforeEach(() => {
    vi.mocked(createGroup).mockReset();
    vi.mocked(updateGroup).mockReset();
  });

  afterEach(unmountAll);

  it('creates a department under the preset parent', async () => {
    const created = { ...platform, id: 'new', name: '基础组' };
    vi.mocked(createGroup).mockResolvedValue(created);
    const { props, onSaved } = open({ parentId: 'rd' });
    await flush();

    expect(document.body.textContent).toContain('新建部门');
    expect(stub().dataset.value).toBe('["rd"]');
    expect(stub().dataset.exclude).toBe('[]');
    expect(stub().dataset.placeholder).toBe('无');
    // 占位文字「无」不是字段名，读屏读字段标签
    expect(stub().getAttribute('aria-label')).toBe('上级部门');
    const submit = findByText('保存');
    expect(submit?.hasAttribute('disabled')).toBe(true);

    typeInto(nameInput(), ' 基础组 ');
    await flush();
    submit?.click();
    await flush();

    expect(createGroup).toHaveBeenCalledWith({ name: '基础组', parent_id: 'rd', sort_order: 0 });
    expect(onSaved).toHaveBeenCalledWith(created);
    expect(props.modelValue).toBe(false);
  });

  it('edits a department and moves it to the top level with an explicit null', async () => {
    vi.mocked(updateGroup).mockResolvedValue({ ...platform, parent_id: null });
    const { onSaved } = open({ group: platform });
    await flush();

    expect(document.body.textContent).toContain('编辑部门');
    expect(nameInput().value).toBe('平台部');
    // 上级不能选它自己和它的下级
    expect(stub().dataset.exclude).toBe('["platform"]');

    stub().querySelector('button')?.click();
    await flush();
    findByText('保存')?.click();
    await flush();

    expect(updateGroup).toHaveBeenCalledWith('platform', { parent_id: null });
    expect(onSaved).toHaveBeenCalledWith({ ...platform, parent_id: null });
  });

  it('closes without a request when nothing changed', async () => {
    const { onSaved, props } = open({ group: platform });
    await flush();
    findByText('保存')?.click();
    await flush();

    expect(updateGroup).not.toHaveBeenCalled();
    expect(onSaved).toHaveBeenCalledWith(platform);
    expect(props.modelValue).toBe(false);
  });

  it('shows a duplicate name under the name field and stays open', async () => {
    vi.mocked(createGroup).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: '同一上级下已有同名部门',
        status: 409,
        code: 'GROUP_NAME_TAKEN',
      }),
    );
    const { props, onSaved } = open();
    await flush();
    typeInto(nameInput(), '平台部');
    await flush();
    findByText('保存')?.click();
    // 表单项的错误文字有 100ms 防抖：轮询等它出现，不靠固定时长（并行跑测试时会变慢）
    await vi.waitFor(() =>
      expect(document.querySelector('.el-form-item__error')?.textContent).toContain(
        '同一上级下已有同名部门',
      ),
    );
    expect(onSaved).not.toHaveBeenCalled();
    expect(props.modelValue).toBe(true);

    typeInto(nameInput(), '平台二部');
    await vi.waitFor(() => expect(document.querySelector('.el-form-item.is-error')).toBeNull());
  });

  it.each([
    ['研发\u200b中心', '不能包含不可见字符或控制字符'],
    ['研发/中心', '部门名不能包含斜杠'],
    ['研发／中心', '部门名不能包含斜杠'],
  ])('checks the name %j before saving', async (name, message) => {
    open();
    await flush();
    typeInto(nameInput(), name);
    await flush();
    findByText('保存')?.click();

    await vi.waitFor(() =>
      expect(document.querySelector('.el-form-item__error')?.textContent).toContain(message),
    );
    expect(createGroup).not.toHaveBeenCalled();
  });

  it('submits through the hidden button that Enter uses', async () => {
    vi.mocked(createGroup).mockResolvedValue({ ...platform, id: 'new', name: '基础组' });
    const { onSaved } = open();
    await flush();
    typeInto(nameInput(), '基础组');
    await flush();

    const hidden = document.querySelector<HTMLButtonElement>('form button[type="submit"]');
    expect(hidden?.tabIndex).toBe(-1);
    expect(hidden?.getAttribute('aria-hidden')).toBe('true');
    hidden?.click();
    await flush();

    expect(createGroup).toHaveBeenCalledTimes(1);
    expect(onSaved).toHaveBeenCalled();
  });
});
