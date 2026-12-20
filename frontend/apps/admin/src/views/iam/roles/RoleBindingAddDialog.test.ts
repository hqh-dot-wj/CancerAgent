import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { SubjectOut } from '@/api/directory';
import { addRoleBinding, type BindingOut, type RoleOut } from '@/api/roles';
import { findByText, flush, ME_ID, mount, unmountAll } from '@/testing';
import RoleBindingAddDialog from './RoleBindingAddDialog.vue';

vi.mock('@/api/roles', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/roles')>()),
  addRoleBinding: vi.fn(),
}));

const picked = vi.hoisted(() => ({ subjects: [] as unknown[] }));

// 选人组件换成替身：显示收到的属性，点一下就选中 picked.subjects
vi.mock('@/components/iam/SubjectPicker.vue', async () => {
  const { defineComponent, h } = await import('vue');
  return {
    default: defineComponent({
      name: 'SubjectPicker',
      props: {
        modelValue: { type: Array, required: true },
        types: { type: Array, default: () => [] },
        multiple: { type: Boolean, default: false },
        exclude: { type: Array, default: () => [] },
      },
      emits: ['update:modelValue'],
      setup(props, { emit }) {
        return () =>
          h('button', {
            type: 'button',
            class: 'picker-stub',
            'data-types': JSON.stringify(props.types),
            'data-multiple': String(props.multiple),
            'data-exclude': JSON.stringify(props.exclude),
            onClick: () => emit('update:modelValue', picked.subjects),
          });
      },
    }),
  };
});

function role(extra: Partial<RoleOut> = {}): RoleOut {
  return {
    id: 'builder',
    name: '搭建者',
    description: '',
    is_system: false,
    permissions: ['agent.create'],
    group_bindable: true,
    user_count: 1,
    group_count: 1,
    created_at: '2026-12-20T00:00:00Z',
    updated_at: '2026-12-20T00:00:00Z',
    ...extra,
  };
}

const superAdmin = role({
  id: 'role_super_admin',
  name: '超级管理员',
  is_system: true,
  permissions: [],
  group_bindable: false,
});
const bindings: BindingOut[] = [
  {
    subject: { subject_type: 'group', subject_id: 'g1', name: '平台部', detail: null },
    granted_by: null,
    granted_at: '2026-12-01T08:00:00Z',
  },
];
const alice: SubjectOut = {
  subject_type: 'user',
  subject_id: 'u1',
  name: '爱丽丝',
  detail: 'alice',
};
const ASSIGNER = { permissions: ['iam.role.assign', 'iam.directory.read', 'agent.create'] };

function picker(): HTMLElement {
  return document.querySelector<HTMLElement>('.picker-stub') as HTMLElement;
}

function open(
  target: RoleOut,
  viewer = ASSIGNER as { permissions?: string[]; superAdmin?: boolean },
) {
  const onAdded = vi.fn();
  const mounted = mount(
    RoleBindingAddDialog,
    {
      modelValue: true,
      role: target,
      bindings,
      onAdded,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    viewer,
  );
  return { ...mounted, onAdded };
}

describe('RoleBindingAddDialog', () => {
  beforeEach(() => {
    vi.mocked(addRoleBinding).mockReset();
    picked.subjects = [alice];
  });

  afterEach(unmountAll);

  it('offers users and departments for a group-bindable role, one at a time', async () => {
    open(role());
    await flush();
    expect(picker().dataset.types).toBe('["user","group"]');
    expect(picker().dataset.multiple).toBe('false');
    expect(JSON.parse(picker().dataset.exclude ?? '[]')).toEqual([
      { subject_type: 'group', subject_id: 'g1' },
      { subject_type: 'user', subject_id: ME_ID },
    ]);
  });

  it('offers only users for a personal-only role', async () => {
    open(role({ group_bindable: false }));
    await flush();
    expect(picker().dataset.types).toBe('["user"]');
  });

  it('adds the picked subject', async () => {
    vi.mocked(addRoleBinding).mockResolvedValue();
    const { props, onAdded } = open(role());
    await flush();
    const submit = findByText('添加');
    expect(submit?.hasAttribute('disabled')).toBe(true);

    picker().click();
    await flush();
    submit?.click();
    await flush();

    expect(addRoleBinding).toHaveBeenCalledWith('builder', {
      subject_type: 'user',
      subject_id: 'u1',
    });
    expect(onAdded).toHaveBeenCalled();
    expect(props.modelValue).toBe(false);
  });

  it('asks again before making someone a super admin', async () => {
    vi.mocked(addRoleBinding).mockResolvedValue();
    const { onAdded } = open(superAdmin, { superAdmin: true });
    await flush();
    expect(picker().dataset.types).toBe('["user"]');

    picker().click();
    await flush();
    findByText('添加', 'button', document.querySelector('.el-dialog') as HTMLElement)?.click();
    await flush();

    const box = document.querySelector('.el-message-box') as HTMLElement;
    expect(box.textContent).toContain('爱丽丝 将拥有全部权限。');
    expect(addRoleBinding).not.toHaveBeenCalled();
    findByText('添加', 'button', box)?.click();
    await flush();

    expect(addRoleBinding).toHaveBeenCalledWith('role_super_admin', {
      subject_type: 'user',
      subject_id: 'u1',
    });
    expect(onAdded).toHaveBeenCalled();
  });

  it('stays open and shows the error when adding fails', async () => {
    vi.mocked(addRoleBinding).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'not allowed',
        status: 409,
        code: 'GROUP_BINDING_NOT_ALLOWED',
      }),
    );
    const { props, onAdded } = open(role());
    await flush();
    picker().click();
    await flush();
    findByText('添加')?.click();
    await flush();

    expect(onAdded).not.toHaveBeenCalled();
    expect(props.modelValue).toBe(true);
    expect(document.querySelector('.el-message--error')?.textContent).toContain(
      '这个角色只能分配给个人，不能分配给部门',
    );
  });
});
