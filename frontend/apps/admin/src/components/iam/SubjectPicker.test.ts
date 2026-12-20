import { afterEach, describe, expect, it, vi } from 'vitest';
import type { SubjectOut } from '@/api/directory';
import { mount, typeInto, unmountAll } from '@/testing';
import SubjectPicker from './SubjectPicker.vue';

const ZHANG: SubjectOut = {
  subject_type: 'user',
  subject_id: 'u-zhang',
  name: '张三',
  detail: 'zhangsan',
};
const ZHAO: SubjectOut = {
  subject_type: 'user',
  subject_id: 'u-zhao',
  name: '赵六',
  detail: 'zhaoliu',
};
// 远程搜索有 300ms 防抖，并行跑测试时还会更慢
const SEARCH_TIMEOUT_MS = 3000;

function mountPicker(multiple: boolean) {
  const mounted = mount(SubjectPicker, {
    modelValue: [] as SubjectOut[],
    multiple,
    types: ['user'],
    searcher: vi.fn(async () => [ZHANG, ZHAO]),
    'onUpdate:modelValue': (value: SubjectOut[]) => {
      mounted.props.modelValue = value;
    },
  });
  return mounted;
}

function field(root: HTMLElement): HTMLInputElement {
  return root.querySelector('input') as HTMLInputElement;
}

function option(name: string): HTMLElement | undefined {
  return [...document.querySelectorAll<HTMLElement>('.el-select-dropdown__item')].find((item) =>
    item.textContent?.includes(name),
  );
}

/** 输入关键词，等下拉展开、搜索结果出现后点选 name */
async function searchAndPick(root: HTMLElement, query: string, name: string): Promise<void> {
  const input = field(root);
  input.focus();
  typeInto(input, query);
  await vi.waitFor(
    () => {
      expect(input.getAttribute('aria-expanded')).toBe('true');
      expect(option(name)).toBeDefined();
    },
    { timeout: SEARCH_TIMEOUT_MS },
  );
  option(name)?.click();
}

afterEach(unmountAll);

describe('SubjectPicker', () => {
  it('collapses the dropdown after each pick in multiple mode and keeps focus for the next search', async () => {
    const { root, props } = mountPicker(true);

    await searchAndPick(root, '张', '张三');
    await vi.waitFor(() => expect(field(root).getAttribute('aria-expanded')).toBe('false'));
    expect(props.modelValue).toEqual([ZHANG]);
    expect(document.activeElement).toBe(field(root));

    await searchAndPick(root, '赵', '赵六');
    await vi.waitFor(() => expect(field(root).getAttribute('aria-expanded')).toBe('false'));
    expect(props.modelValue).toEqual([ZHANG, ZHAO]);
  });

  it('picks a single subject and closes as before', async () => {
    const { root, props } = mountPicker(false);

    await searchAndPick(root, '张', '张三');
    await vi.waitFor(() => expect(field(root).getAttribute('aria-expanded')).toBe('false'));
    expect(props.modelValue).toEqual([ZHANG]);
  });
});
