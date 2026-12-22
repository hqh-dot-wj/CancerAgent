import { afterEach, describe, expect, it, vi } from 'vitest';
import { flush, mount, typeInto, unmountAll } from '@/testing';
import { PARAM_SPECS } from '@/views/knowledge/retrieval/retrievalOptions';
import RetrievalOptionsFields from './RetrievalOptionsFields.vue';

function setup(props: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const mounted = mount(RetrievalOptionsFields, {
    nodeId: 'agent',
    base: ['knowledge', 'options'],
    onApply,
    ...props,
  });
  return { ...mounted, onApply };
}

function input(label: string): HTMLInputElement | null {
  return document.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`);
}

function change(field: HTMLInputElement | null, value: string): void {
  typeInto(field!, value);
  field?.dispatchEvent(new Event('change', { bubbles: true }));
}

describe('RetrievalOptionsFields', () => {
  afterEach(() => {
    unmountAll();
  });

  it('has the rerank switch and every numeric param, blank meaning each base’s default', () => {
    const { root } = setup({ options: { rerank: true } });
    const numbers = [...root.querySelectorAll<HTMLInputElement>('.el-input-number input')];
    expect(numbers).toHaveLength(PARAM_SPECS.length);
    expect(numbers.every((item) => item.value === '' && item.placeholder === '默认')).toBe(true);
    expect(root.querySelector('.el-switch.is-checked')).not.toBeNull();
  });

  it('writes each param at its path under base, and null when cleared', async () => {
    const { onApply } = setup({ options: { rerank: true, top_n: 5 } });
    change(input('返回条数'), '8');
    await flush();
    change(input('返回条数'), '');
    await flush();
    expect(onApply.mock.calls.map(([op]) => op)).toEqual([
      { type: 'node.config', nodeId: 'agent', path: ['knowledge', 'options', 'top_n'], value: 8 },
      {
        type: 'node.config',
        nodeId: 'agent',
        path: ['knowledge', 'options', 'top_n'],
        value: null,
      },
    ]);
  });

  it('turns rerank off and disables the rerank-only params', async () => {
    const { root, props, onApply } = setup({ options: { rerank: true } });
    root.querySelector<HTMLElement>('.el-switch')?.click();
    await flush();
    expect(onApply).toHaveBeenLastCalledWith({
      type: 'node.config',
      nodeId: 'agent',
      path: ['knowledge', 'options', 'rerank'],
      value: false,
    });
    expect(input('重排阈值')?.disabled).toBe(false);
    Object.assign(props, { options: { rerank: false } });
    await flush();
    expect(input('重排阈值')?.disabled).toBe(true);
    expect(input('重排候选数')?.disabled).toBe(true);
    expect(input('返回条数')?.disabled).toBe(false);
  });
});
