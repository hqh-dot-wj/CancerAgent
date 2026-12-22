import { afterEach, describe, expect, it, vi } from 'vitest';
import { flush, mount, unmountAll } from '@/testing';
import TrendChart from './TrendChart.vue';
import { xLabelIndexes, yTicks } from './trendChart';

const DAYS = ['12-18', '12-19', '12-20'];
const MANY_POINTS = 30;
const MAX_X_LABELS = 8;

function times(value: number): string {
  return `${value} 次`;
}

function ratio(value: number): string {
  return value.toFixed(2);
}

function bars(root: HTMLElement): SVGRectElement[] {
  return [...root.querySelectorAll<SVGRectElement>('.trend-chart__bar')];
}

function texts(root: HTMLElement, selector: string): string[] {
  return [...root.querySelectorAll(selector)].map((node) => node.textContent?.trim() ?? '');
}

async function hover(root: HTMLElement, index: number): Promise<HTMLElement> {
  root.querySelectorAll('.trend-chart__hit')[index]?.dispatchEvent(new MouseEvent('mouseenter'));
  return vi.waitFor(() => {
    const tip = root.querySelector<HTMLElement>('.trend-chart__tooltip');
    if (!tip) {
      throw new Error('悬停提示还没出现');
    }
    return tip;
  });
}

describe('TrendChart', () => {
  afterEach(unmountAll);

  it('draws one bar per point for a single series without a legend', async () => {
    const { root } = mount(TrendChart, {
      labels: DAYS,
      series: [{ name: '调用次数', values: [3, 8, null] }],
      format: times,
      titles: ['2026-12-18', '2026-12-19', '2026-12-20'],
    });
    await flush();

    const [low, high] = bars(root);
    expect(bars(root)).toHaveLength(2);
    expect(Number(high?.getAttribute('height'))).toBeGreaterThan(
      Number(low?.getAttribute('height')),
    );
    expect(root.querySelector('.trend-chart__legend')).toBeNull();
    expect(root.querySelector('.trend-chart__line')).toBeNull();
    expect(texts(root, '.trend-chart__tick--x')).toEqual(DAYS);
    expect(texts(root, '.trend-chart__tick--y')).toEqual(['0 次', '2 次', '4 次', '6 次', '8 次']);

    const tip = await hover(root, 1);
    expect(tip.textContent).toContain('2026-12-19');
    expect(tip.textContent).toContain('调用次数');
    expect(tip.textContent).toContain('8 次');
    expect(bars(root)[1]?.classList.contains('is-active')).toBe(true);

    root.querySelector('.trend-chart__canvas')?.dispatchEvent(new MouseEvent('mouseleave'));
    await vi.waitFor(() => expect(root.querySelector('.trend-chart__tooltip')).toBeNull());
  });

  it('draws one line per series with a legend and breaks lines at missing values', async () => {
    const { root } = mount(TrendChart, {
      kind: 'line',
      labels: DAYS,
      series: [
        { name: 'Recall@5', values: [0.6, null, 0.8] },
        { name: 'MRR', values: [0.4, 0.5, 0.55] },
      ],
      format: ratio,
    });
    await flush();

    expect(bars(root)).toHaveLength(0);
    expect(texts(root, '.trend-chart__legend li')).toEqual(['Recall@5', 'MRR']);
    const [recall, mrr] = [...root.querySelectorAll('.trend-chart__line')];
    expect(recall?.getAttribute('d')?.match(/M/g)).toHaveLength(2);
    expect(mrr?.getAttribute('d')?.match(/M/g)).toHaveLength(1);
    expect(root.querySelectorAll('.trend-chart__point')).toHaveLength(5);
    expect(texts(root, '.trend-chart__tick--y')).toEqual(['0.00', '0.20', '0.40', '0.60', '0.80']);

    const tip = await hover(root, 1);
    expect(tip.textContent).toContain('12-19');
    expect(tip.textContent).toContain('MRR');
    expect(tip.textContent).toContain('0.50');
    expect(tip.textContent).toContain('—');
    expect(root.querySelector('.trend-chart__guide')).not.toBeNull();
  });

  it('formats axis ticks with formatTick when given', async () => {
    const { root } = mount(TrendChart, {
      labels: DAYS,
      series: [{ name: '费用', values: [1, 2, 3] }],
      format: (value: number) => `¥${value.toFixed(2)}`,
      formatTick: (value: number) => `${value}`,
    });
    await flush();

    expect(texts(root, '.trend-chart__tick--y')[1]).toBe('1');
    const tip = await hover(root, 2);
    expect(tip.textContent).toContain('¥3.00');
  });

  it('shows the empty text without points or without any value', async () => {
    const { root, props } = mount(TrendChart, {
      labels: [] as string[],
      series: [{ name: '调用次数', values: [] as (number | null)[] }],
      emptyText: '暂无调用',
    });
    await flush();
    expect(root.textContent).toContain('暂无调用');
    expect(root.querySelector('svg')).toBeNull();

    props.labels = DAYS;
    props.series = [{ name: '调用次数', values: [null, null, null] }];
    await flush();
    expect(root.textContent).toContain('暂无调用');

    props.series = [{ name: '调用次数', values: [0, 0, 0] }];
    await flush();
    expect(root.querySelector('svg')).not.toBeNull();
    expect(texts(root, '.trend-chart__tick--y')).toEqual(['0', '0.5', '1']);
  });

  it('falls back to the common empty text', async () => {
    const { root } = mount(TrendChart, { labels: [] as string[], series: [] });
    await flush();
    expect(root.textContent).toContain('暂无数据');
  });

  it('thins out axis labels when there are many points', () => {
    const shown = xLabelIndexes(MANY_POINTS);
    expect(shown.length).toBeLessThanOrEqual(MAX_X_LABELS);
    expect(shown[0]).toBe(0);
    expect(xLabelIndexes(DAYS.length)).toEqual([0, 1, 2]);
  });

  it('rounds tick steps to 1, 2 or 5 times a power of ten', () => {
    expect(yTicks([{ name: 'a', values: [930] }])).toEqual([0, 500, 1000]);
    expect(yTicks([{ name: 'a', values: [0.3] }])).toEqual([0, 0.1, 0.2, 0.3]);
    expect(yTicks([{ name: 'a', values: [17] }])).toEqual([0, 5, 10, 15, 20]);
  });
});
