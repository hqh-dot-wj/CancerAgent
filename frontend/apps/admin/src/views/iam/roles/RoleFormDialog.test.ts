import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createRole, type RoleOut, updateRole } from '@/api/roles';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import RoleFormDialog from './RoleFormDialog.vue';

vi.mock('@/api/roles', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/roles')>()),
  createRole: vi.fn(),
  updateRole: vi.fn(),
}));

const MANAGER = { permissions: ['iam.role.read', 'iam.role.manage'] };
const builder: RoleOut = {
  id: 'builder',
  name: '搭建者',
  description: '新建智能体',
  is_system: false,
  permissions: ['agent.create'],
  group_bindable: true,
  user_count: 3,
  group_count: 0,
  created_at: '2026-12-20T00:00:00Z',
  updated_at: '2026-12-20T00:00:00Z',
};

function field(name: string): HTMLInputElement {
  return document.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
}

/** 挂在该字段下面的错误文字 */
function errorUnder(name: string): string {
  const item = field(name).closest('.el-form-item');
  return item?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

function open(role?: RoleOut) {
  const onSaved = vi.fn();
  const mounted = mount(
    RoleFormDialog,
    {
      modelValue: true,
      role,
      onSaved,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    MANAGER,
  );
  return { ...mounted, onSaved };
}

describe('RoleFormDialog', () => {
  beforeEach(() => {
    vi.mocked(createRole).mockReset();
    vi.mocked(updateRole).mockReset();
  });

  afterEach(unmountAll);

  it('creates a role with a name and description only', async () => {
    const created = { ...builder, id: 'ops', name: '运维', description: '', permissions: [] };
    vi.mocked(createRole).mockResolvedValue(created);
    const { props, onSaved } = open();
    await flush();

    expect(document.querySelector('.el-dialog__title')?.textContent).toBe('新建角色');
    expect(field('name').maxLength).toBe(64);
    expect(field('description').maxLength).toBe(255);
    const submit = findByText('保存');
    expect(submit?.hasAttribute('disabled')).toBe(true);

    typeInto(field('name'), ' 运维 ');
    typeInto(field('description'), ' 日常运维 ');
    await flush();
    submit?.click();
    await flush();

    expect(createRole).toHaveBeenCalledWith({
      name: '运维',
      description: '日常运维',
      permissions: [],
    });
    expect(onSaved).toHaveBeenCalledWith(created);
    expect(props.modelValue).toBe(false);
  });

  it('submits with Enter in the name field', async () => {
    vi.mocked(createRole).mockResolvedValue(builder);
    open();
    await flush();
    typeInto(field('name'), '运维');
    await flush();
    document.querySelector('form')?.dispatchEvent(new Event('submit', { cancelable: true }));
    await flush();
    expect(createRole).toHaveBeenCalledTimes(1);
  });

  it('edits only the changed fields', async () => {
    vi.mocked(updateRole).mockResolvedValue({ ...builder, description: '' });
    const { onSaved } = open(builder);
    await flush();

    expect(document.querySelector('.el-dialog__title')?.textContent).toBe('编辑角色');
    expect(field('name').value).toBe('搭建者');
    expect(field('description').value).toBe('新建智能体');

    typeInto(field('description'), '');
    await flush();
    findByText('保存')?.click();
    await flush();

    expect(updateRole).toHaveBeenCalledWith('builder', { description: '' });
    expect(onSaved).toHaveBeenCalledWith({ ...builder, description: '' });
  });

  it('closes without a request when nothing changed', async () => {
    const { props, onSaved } = open(builder);
    await flush();
    findByText('保存')?.click();
    await flush();
    expect(updateRole).not.toHaveBeenCalled();
    expect(onSaved).toHaveBeenCalledWith(builder);
    expect(props.modelValue).toBe(false);
  });

  it('shows a duplicate name under the name field and stays open', async () => {
    vi.mocked(createRole).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'taken',
        status: 409,
        code: 'ROLE_NAME_TAKEN',
      }),
    );
    const { props, onSaved } = open();
    await flush();
    typeInto(field('name'), '搭建者');
    await flush();
    findByText('保存')?.click();
    await vi.waitFor(() =>
      expect(document.querySelector('.el-form-item__error')?.textContent).toContain(
        '角色名已被使用',
      ),
    );
    expect(onSaved).not.toHaveBeenCalled();
    expect(props.modelValue).toBe(true);
  });

  it('checks the name and the description before saving', async () => {
    open();
    await flush();
    typeInto(field('name'), '运维\u202e');
    typeInto(field('description'), '日常\t运维');
    await flush();
    findByText('保存')?.click();

    await vi.waitFor(() => expect(errorUnder('name')).toBe('不能包含不可见字符或控制字符'));
    await vi.waitFor(() => expect(errorUnder('description')).toBe('不能包含不可见字符或控制字符'));
    expect(createRole).not.toHaveBeenCalled();
  });

  it('keeps line breaks in the description', async () => {
    vi.mocked(createRole).mockResolvedValue(builder);
    open();
    await flush();
    typeInto(field('name'), '运维');
    typeInto(field('description'), '日常运维\n值班');
    await flush();
    findByText('保存')?.click();
    await flush();

    expect(createRole).toHaveBeenCalledWith({
      name: '运维',
      description: '日常运维\n值班',
      permissions: [],
    });
  });

  it('submits through the hidden button that Enter uses', async () => {
    vi.mocked(createRole).mockResolvedValue(builder);
    open();
    await flush();
    typeInto(field('name'), '运维');
    await flush();

    const hidden = document.querySelector<HTMLButtonElement>('form button[type="submit"]');
    expect(hidden?.tabIndex).toBe(-1);
    hidden?.click();
    await flush();
    expect(createRole).toHaveBeenCalledTimes(1);
  });
});
