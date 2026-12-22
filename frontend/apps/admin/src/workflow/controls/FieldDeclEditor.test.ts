import { afterEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import type { FieldDecl, VarType } from '../dsl/types';
import { newFieldDecl } from './fieldDecl';
import FieldDeclEditor from './FieldDeclEditor.vue';

const TYPES: VarType[] = ['string', 'number', 'boolean', 'array[string]'];

function field(name: string, extra: Partial<FieldDecl> = {}): FieldDecl {
  return { ...newFieldDecl(name, 'string'), ...extra };
}

function setup(fields: FieldDecl[], props: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const mounted = mount(FieldDeclEditor, {
    nodeId: 'start',
    base: ['inputs'],
    fields,
    types: TYPES,
    reserved: ['query', 'files'],
    namePrefix: 'input',
    onApply,
    ...props,
  });
  return { ...mounted, onApply };
}

function inputs(root: HTMLElement, label: string): HTMLInputElement[] {
  return [...root.querySelectorAll<HTMLInputElement>(`input[aria-label="${label}"]`)];
}

async function choose(input: HTMLInputElement | undefined, option: string): Promise<void> {
  input?.closest('.el-select')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
  await flush();
  const list = document.getElementById(input?.getAttribute('aria-controls') ?? '');
  const items = [...(list?.querySelectorAll<HTMLElement>('.el-select-dropdown__item') ?? [])];
  items.find((item) => item.textContent?.trim() === option)?.click();
  await flush();
}

function lastOp(onApply: ReturnType<typeof vi.fn>): unknown {
  return onApply.mock.calls.at(-1)?.[0];
}

describe('FieldDeclEditor', () => {
  afterEach(() => {
    unmountAll();
  });

  it('edits one cell at its path, masking the name', () => {
    const { root, onApply } = setup([field('city'), field('age', { type: 'number' })]);
    typeInto(inputs(root, '名字')[1]!, 'Order-ID');
    expect(lastOp(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'start',
      path: ['inputs', 1, 'name'],
      value: 'orderid',
    });
    typeInto(inputs(root, '显示名')[0]!, '城市');
    expect(lastOp(onApply)).toMatchObject({ path: ['inputs', 0, 'label'], value: '城市' });
  });

  it('shows options and max length only for text fields', () => {
    const { root } = setup([field('city'), field('age', { type: 'number' })]);
    expect(inputs(root, '最大长度')).toHaveLength(1);
    expect(inputs(root, '可选值')).toHaveLength(1);
  });

  it('marks reserved and duplicate names in place', async () => {
    const { root } = setup([field('query'), field('city'), field('city')]);
    // ElFormItem 的错误文字晚 100ms 才出来
    await vi.waitFor(() => {
      const errors = [...root.querySelectorAll('.el-form-item__error')].map((item) =>
        item.textContent?.trim(),
      );
      expect(errors).toEqual(['保留名', '重名']);
    });
  });

  it('adds a row with a free name and removes rows as whole-list changes', () => {
    const fields = [field('input_1')];
    const { root, onApply } = setup(fields);
    findByText('添加', 'button', root)?.click();
    expect(lastOp(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'start',
      path: ['inputs'],
      value: [fields[0], newFieldDecl('input_2', 'string')],
    });
    root.querySelector<HTMLElement>('button[aria-label="删除"]')?.click();
    expect(lastOp(onApply)).toMatchObject({ path: ['inputs'], value: [] });
  });

  it('cannot add past the limit', () => {
    const { root } = setup([field('a'), field('b')], { max: 2 });
    expect(findByText('添加', 'button', root)?.hasAttribute('disabled')).toBe(true);
  });

  it('cannot remove below the minimum', async () => {
    const { root, props, onApply } = setup([field('a')], { min: 1 });
    const remove = () => [...root.querySelectorAll<HTMLButtonElement>('button[aria-label="删除"]')];
    expect(remove().map((button) => button.disabled)).toEqual([true]);
    remove()[0]?.click();
    expect(onApply).not.toHaveBeenCalled();
    props.fields = [field('a'), field('b')];
    await flush();
    expect(remove().map((button) => button.disabled)).toEqual([false, false]);
  });

  it('replaces the whole row when the type changes, dropping text-only settings', async () => {
    const city = field('city', { options: ['北京'], max_length: 10, default: { value: '北京' } });
    const { root, onApply } = setup([city]);
    await choose(inputs(root, '类型')[0], '数字');
    expect(lastOp(onApply)).toEqual({
      type: 'node.config',
      nodeId: 'start',
      path: ['inputs', 0],
      value: { ...city, type: 'number', options: [], max_length: null, default: null },
    });
  });

  it('says so when there are no fields', () => {
    const { root } = setup([]);
    expect(root.textContent).toContain('暂无字段');
  });
});
