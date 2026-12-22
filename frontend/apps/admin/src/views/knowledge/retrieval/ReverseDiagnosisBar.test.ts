import { afterEach, describe, expect, it, vi } from 'vitest';
import { flush, mount, unmountAll } from '@/testing';
import type { FunnelMetrics, ReverseStage } from './reverseDiagnosis';
import ReverseDiagnosisBar from './ReverseDiagnosisBar.vue';

function metrics(patch: Partial<FunnelMetrics> = {}): FunnelMetrics {
  return {
    outputCount: 1,
    topN: 5,
    rerankOn: true,
    rerankKept: 3,
    threshold: null,
    fusedCount: 8,
    routeHitsTotal: 15,
    termCount: 2,
    questionHitCount: 1,
    drops: { rerank: [], output: [] },
    ...patch,
  };
}

function nodes(): HTMLButtonElement[] {
  return [...document.querySelectorAll<HTMLButtonElement>('.reverse-bar__node')];
}

function texts(selector: string): string[] {
  return [...document.querySelectorAll(selector)].map(
    (el) => el.textContent?.replace(/\s+/g, ' ').trim() ?? '',
  );
}

function open(current: FunnelMetrics, stage: ReverseStage = 'rerank') {
  const onUpdate = vi.fn();
  const mounted = mount(ReverseDiagnosisBar, {
    metrics: current,
    modelValue: stage,
    'onUpdate:modelValue': onUpdate,
  });
  return { ...mounted, onUpdate };
}

describe('ReverseDiagnosisBar', () => {
  afterEach(unmountAll);

  it('names the five stages from output back to source, without numbers', async () => {
    open(metrics());
    await flush();
    expect(texts('.reverse-bar__name')).toEqual([
      '输出段落',
      '重排与阈值',
      'RRF 融合',
      '双路召回',
      '源分块',
    ]);
    expect(texts('.reverse-bar__value')).toEqual(['1 / 5', '3', '8', '2 · 15', '1']);
    expect(document.querySelector('.reverse-bar__drops')).toBeNull();
  });

  it('counts what each stage dropped, by reason', async () => {
    open(
      metrics({
        drops: {
          rerank: [
            { outcome: 'not_reranked', count: 4 },
            { outcome: 'below_threshold', count: 1 },
          ],
          output: [
            { outcome: 'merged', count: 2 },
            { outcome: 'top_n_cut', count: 3 },
          ],
        },
      }),
    );
    await flush();
    const nodeDrops = nodes().map((node) =>
      [...node.querySelectorAll('.reverse-bar__drops span')].map((span) =>
        span.textContent?.replace(/\s+/g, ' ').trim(),
      ),
    );
    expect(nodeDrops).toEqual([
      ['同段已入选 2', '超出条数 3'],
      ['未进重排 4', '低于阈值 1'],
      [],
      [],
      [],
    ]);
  });

  it('says the rerank stage was skipped when rerank was off', async () => {
    open(metrics({ rerankOn: false }));
    await flush();
    expect(texts('.reverse-bar__value')[1]).toBe('未重排');
  });

  it('marks the selected stage and reports a click through v-model', async () => {
    const { onUpdate } = open(metrics(), 'rerank');
    await flush();
    expect(nodes().map((node) => node.getAttribute('aria-selected'))).toEqual([
      'false',
      'true',
      'false',
      'false',
      'false',
    ]);
    nodes()[3]?.click();
    await flush();
    expect(onUpdate).toHaveBeenCalledWith('recall');
  });

  it('warns on an empty output, a budget cut and candidates below the threshold', async () => {
    open(metrics());
    await flush();
    expect(nodes().filter((node) => node.classList.contains('is-warn'))).toHaveLength(0);
    unmountAll();

    open(
      metrics({
        outputCount: 0,
        drops: { rerank: [{ outcome: 'below_threshold', count: 2 }], output: [] },
      }),
    );
    await flush();
    expect(nodes().map((node) => node.classList.contains('is-warn'))).toEqual([
      true,
      true,
      false,
      false,
      false,
    ]);
    unmountAll();

    open(metrics({ drops: { rerank: [], output: [{ outcome: 'budget_cut', count: 1 }] } }));
    await flush();
    expect(nodes()[0]?.classList.contains('is-warn')).toBe(true);
  });
});
