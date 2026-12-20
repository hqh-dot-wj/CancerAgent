import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { SubjectOut } from '@/api/directory';
import { addGroupMembers } from '@/api/groups';
import GroupMembersAddDialog from './GroupMembersAddDialog.vue';
import { findByText, flush, ME_ID, mount, unmountAll } from '@/testing';

vi.mock('@/api/groups', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/groups')>()),
  addGroupMembers: vi.fn(),
}));

const picked = vi.hoisted(() => ({ subjects: [] as unknown[] }));

// 选人组件换成替身：显示收到的属性，点一下就选中 picked.subjects
vi.mock('@/components/iam/SubjectPicker.vue', async () => {
  const { defineComponent, h } = await import('vue');
  return {
    default: defineComponent({
      name: 'SubjectPicker',
      inheritAttrs: false,
      props: {
        modelValue: { type: Array, required: true },
        types: { type: Array, default: () => [] },
        multiple: { type: Boolean, default: false },
        exclude: { type: Array, default: () => [] },
      },
      emits: ['update:modelValue'],
      setup(props, { attrs, emit }) {
        return () =>
          h('button', {
            type: 'button',
            class: 'picker-stub',
            'data-types': JSON.stringify(props.types),
            'data-multiple': String(props.multiple),
            'data-exclude': JSON.stringify(props.exclude),
            'data-limit': String(attrs['multiple-limit'] ?? attrs.multipleLimit),
            onClick: () => emit('update:modelValue', picked.subjects),
          });
      },
    }),
  };
});

const alice: SubjectOut = {
  subject_type: 'user',
  subject_id: 'u1',
  name: '爱丽丝',
  detail: 'alice',
};
const bob: SubjectOut = { subject_type: 'user', subject_id: 'u2', name: '鲍勃', detail: 'bob' };
const MANAGER = { permissions: ['iam.group.manage', 'iam.directory.read'] };

function picker(): HTMLElement {
  return document.querySelector<HTMLElement>('.picker-stub') as HTMLElement;
}

function open() {
  const onAdded = vi.fn();
  const mounted = mount(
    GroupMembersAddDialog,
    {
      modelValue: true,
      groupId: 'g1',
      onAdded,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    MANAGER,
  );
  return { ...mounted, onAdded };
}

describe('GroupMembersAddDialog', () => {
  beforeEach(() => {
    vi.mocked(addGroupMembers).mockReset();
    picked.subjects = [alice, bob];
  });

  afterEach(unmountAll);

  it('picks several users, never yourself, at most 200 at a time', async () => {
    open();
    await flush();
    expect(picker().dataset.types).toBe('["user"]');
    expect(picker().dataset.multiple).toBe('true');
    expect(picker().dataset.limit).toBe('200');
    expect(JSON.parse(picker().dataset.exclude ?? '[]')).toEqual([
      { subject_type: 'user', subject_id: ME_ID },
    ]);
  });

  it('adds the picked users in one request', async () => {
    vi.mocked(addGroupMembers).mockResolvedValue();
    const { props, onAdded } = open();
    await flush();
    const submit = findByText('添加');
    expect(submit?.hasAttribute('disabled')).toBe(true);

    picker().click();
    await flush();
    submit?.click();
    await flush();

    expect(addGroupMembers).toHaveBeenCalledWith('g1', ['u1', 'u2']);
    expect(onAdded).toHaveBeenCalled();
    expect(props.modelValue).toBe(false);
  });

  it('stays open and shows the error when adding fails', async () => {
    vi.mocked(addGroupMembers).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: '用户不存在',
        status: 400,
        code: 'USER_NOT_FOUND',
      }),
    );
    const { props, onAdded } = open();
    await flush();
    picker().click();
    await flush();
    findByText('添加')?.click();
    await flush();

    expect(onAdded).not.toHaveBeenCalled();
    expect(props.modelValue).toBe(true);
    expect(document.querySelector('.el-message--error')?.textContent).toContain('用户不存在');
  });
});
