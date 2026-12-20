import { afterEach, describe, expect, it } from 'vitest';
import type { GroupOut } from '@/api/groups';
import { flush, mount, unmountAll } from '@/testing';
import GroupTreeSelect from './GroupTreeSelect.vue';

const groups: GroupOut[] = [
  { id: 'rd', name: '研发中心', parent_id: null, sort_order: 0, member_count: 0 },
];

function accessibleName(): string | null | undefined {
  return document.querySelector('.el-select input')?.getAttribute('aria-label');
}

describe('GroupTreeSelect', () => {
  afterEach(unmountAll);

  it('is named after its placeholder by default', async () => {
    mount(GroupTreeSelect, { modelValue: [], groups, placeholder: '部门' });
    await flush();
    expect(accessibleName()).toBe('部门');
  });

  it('takes the field label when the placeholder is not a field name', async () => {
    mount(GroupTreeSelect, { modelValue: [], groups, placeholder: '无', ariaLabel: '上级部门' });
    await flush();
    expect(accessibleName()).toBe('上级部门');
  });
});
