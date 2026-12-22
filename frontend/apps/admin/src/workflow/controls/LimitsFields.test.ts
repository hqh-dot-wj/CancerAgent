import { afterEach, describe, expect, it, vi } from 'vitest';
import { flush, mount, typeInto, unmountAll } from '@/testing';
import { SAMPLE_LIMIT_BOUNDS } from '@/testing/draftEditor';
import LimitsFields from './LimitsFields.vue';
import RunLimitsFields from './RunLimitsFields.vue';

function input(label: string): HTMLInputElement | null {
  return document.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`);
}

function change(field: HTMLInputElement | null, value: string): void {
  typeInto(field!, value);
  field?.dispatchEvent(new Event('change', { bubbles: true }));
}

function ops(onApply: ReturnType<typeof vi.fn>): unknown[] {
  return onApply.mock.calls.map(([op]) => op);
}

afterEach(() => {
  unmountAll();
});

describe('LimitsFields', () => {
  it('shows the agent limits of this milestone, tool calls since M2.3', async () => {
    const onApply = vi.fn();
    mount(LimitsFields, {
      nodeId: 'agent',
      limits: { max_steps: 5, max_output_tokens: 1000 },
      onApply,
    });
    expect(input('最大步数')?.value).toBe('5');
    expect(input('最大输出 token')?.value).toBe('1000');
    // 没写时显示后端的默认值
    expect(input('最多工具调用')?.value).toBe('10');
    change(input('最多工具调用'), '3');
    await flush();
    expect(ops(onApply)).toEqual([
      { type: 'node.config', nodeId: 'agent', path: ['limits', 'max_tool_calls'], value: 3 },
    ]);
  });

  it('writes each limit at limits/<name>, back to the default when cleared', async () => {
    const onApply = vi.fn();
    mount(LimitsFields, { nodeId: 'agent', limits: { max_steps: 5 }, onApply });
    change(input('最大步数'), '12');
    await flush();
    change(input('最大步数'), '');
    await flush();
    expect(ops(onApply)).toEqual([
      { type: 'node.config', nodeId: 'agent', path: ['limits', 'max_steps'], value: 12 },
      { type: 'node.config', nodeId: 'agent', path: ['limits', 'max_steps'], value: 8 },
    ]);
  });

  it('keeps values within the schema range', async () => {
    const onApply = vi.fn();
    mount(LimitsFields, { nodeId: 'agent', limits: {}, onApply });
    change(input('最大步数'), '99');
    await flush();
    expect(ops(onApply).at(-1)).toMatchObject({ path: ['limits', 'max_steps'], value: 20 });
  });
});

describe('RunLimitsFields', () => {
  it('uses the platform default as the placeholder and its bound as the maximum', async () => {
    const onApply = vi.fn();
    const { max } = SAMPLE_LIMIT_BOUNDS.timeout_seconds;
    const { props } = mount(RunLimitsFields, { limits: {}, bounds: SAMPLE_LIMIT_BOUNDS, onApply });
    const timeout = input('最长时间（秒）');
    expect(timeout?.value).toBe('');
    expect(timeout?.placeholder).toBe(String(SAMPLE_LIMIT_BOUNDS.timeout_seconds.default));
    change(timeout, String(max + 1));
    await flush();
    Object.assign(props, { limits: { timeout_seconds: max } });
    await flush();
    change(timeout, '');
    await flush();
    expect(ops(onApply)).toEqual([
      { type: 'graph.limits', name: 'timeout_seconds', value: max },
      { type: 'graph.limits', name: 'timeout_seconds', value: null },
    ]);
  });

  it('works without bounds (read-only version view)', () => {
    mount(RunLimitsFields, { limits: { max_run_tokens: 5000 }, bounds: null });
    expect(input('最多 token')?.value).toBe('5000');
    expect(input('最多 token')?.placeholder).toBe('');
  });
});
