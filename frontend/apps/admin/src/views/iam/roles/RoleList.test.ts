import { afterEach, describe, expect, it, vi } from 'vitest';
import type { RoleOut } from '@/api/roles';
import { setI18nLocale } from '@/plugins/i18n';
import { flush, mount, unmountAll } from '@/testing';
import RoleList from './RoleList.vue';

function role(id: string, name: string, extra: Partial<RoleOut> = {}): RoleOut {
  return {
    id,
    name,
    description: '',
    is_system: false,
    permissions: [],
    group_bindable: true,
    user_count: 0,
    group_count: 0,
    created_at: '2026-12-20T00:00:00Z',
    updated_at: '2026-12-20T00:00:00Z',
    ...extra,
  };
}

const roles = [
  role('role_super_admin', '超级管理员', { is_system: true, user_count: 1 }),
  role('builder', '搭建者', { user_count: 3, group_count: 1 }),
  role('auditor', '审计员', { group_count: 2 }),
  role('empty', '新角色'),
];

function items(root: HTMLElement): HTMLButtonElement[] {
  return [...root.querySelectorAll<HTMLButtonElement>('.role-list__item')];
}

/** 每一项的各段文字：名称、标签、分配情况 */
function texts(root: HTMLElement): string[][] {
  return items(root).map((item) =>
    [...item.querySelectorAll('.role-list__name, .el-tag, .role-list__usage')].map(
      (part) => part.textContent?.trim() ?? '',
    ),
  );
}

describe('RoleList', () => {
  afterEach(() => {
    unmountAll();
    setI18nLocale('zh-CN');
  });

  it('shows names, the system tag and how widely each role is used', async () => {
    const { root } = mount(RoleList, { roles, modelValue: 'builder' });
    await flush();

    expect(texts(root)).toEqual([
      ['超级管理员', '系统', '1 人'],
      ['搭建者', '3 人 · 1 个部门'],
      ['审计员', '2 个部门'],
      ['新角色'],
    ]);
    expect(root.querySelector('.is-active')?.textContent).toContain('搭建者');
    expect(items(root)[1]?.getAttribute('aria-current')).toBe('true');
  });

  it('pluralises the usage in English', async () => {
    setI18nLocale('en');
    const { root } = mount(RoleList, { roles, modelValue: 'builder' });
    await flush();
    expect(items(root)[0]?.textContent).toContain('1 user');
    expect(items(root)[1]?.textContent).toContain('3 users · 1 department');
    expect(items(root)[2]?.textContent).toContain('2 departments');
  });

  it('selects a role on click', async () => {
    const onUpdate = vi.fn();
    const { root, props } = mount(RoleList, {
      roles,
      modelValue: 'builder',
      'onUpdate:modelValue': onUpdate,
    });
    await flush();
    items(root)[2]?.click();
    expect(onUpdate).toHaveBeenCalledWith('auditor');

    props.modelValue = 'auditor';
    await flush();
    expect(root.querySelector('.is-active')?.textContent).toContain('审计员');
  });
});
