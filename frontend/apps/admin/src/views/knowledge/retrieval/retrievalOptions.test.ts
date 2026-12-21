import { describe, expect, it } from 'vitest';
import { hitScores, pageRange, routeKind } from './hitFormat';
import { buildOptions, emptyOverrides, PARAM_SPECS } from './retrievalOptions';

describe('buildOptions', () => {
  it('sends nothing when no parameter was changed', () => {
    expect(buildOptions(emptyOverrides())).toBeNull();
  });

  it('sends only the filled parameters, with the rerank switch', () => {
    const overrides = {
      ...emptyOverrides(),
      top_n: 3,
      keyword_weight: 0,
      rerank_model_or_route: '@r',
    };
    expect(buildOptions(overrides)).toEqual({
      rerank: true,
      top_n: 3,
      keyword_weight: 0,
      rerank_model_or_route: '@r',
    });
  });

  it('drops the rerank settings once rerank is switched off', () => {
    const overrides = {
      ...emptyOverrides(),
      rerank: false,
      rerank_model_or_route: '@r',
      rerank_candidates: 20,
      rerank_threshold: 0.5,
      rrf_k: 10,
    };
    expect(buildOptions(overrides)).toEqual({ rerank: false, rrf_k: 10 });
  });

  it('keeps every range inside the OpenAPI limits', () => {
    for (const spec of PARAM_SPECS) {
      expect(spec.min, spec.key).toBeLessThan(spec.max);
      expect(spec.step, spec.key).toBeGreaterThan(0);
    }
    const distance = PARAM_SPECS.find((spec) => spec.key === 'max_vector_distance');
    expect(distance?.min).toBeGreaterThan(0);
  });
});

describe('hit formatting', () => {
  it('lists only the scores a hit has', () => {
    expect(hitScores({ rrf: 0.03, rerank: null, vector_distance: null })).toEqual([
      { kind: 'rrf', value: '0.0300' },
    ]);
    expect(hitScores({ rrf: 0.03, rerank: 0.5, vector_distance: 0.25 }).map((s) => s.kind)).toEqual(
      ['rrf', 'rerank', 'distance'],
    );
    expect(hitScores(undefined)).toEqual([]);
  });

  it('shows a page or a page range', () => {
    expect(pageRange({ page_start: null, page_end: null })).toBeNull();
    expect(pageRange({ page_start: 3, page_end: 3 })).toEqual({ start: 3, end: null });
    expect(pageRange({ page_start: 3, page_end: null })).toEqual({ start: 3, end: null });
    expect(pageRange({ page_start: 3, page_end: 5 })).toEqual({ start: 3, end: 5 });
  });

  it('names the keyword and vector routes', () => {
    expect(routeKind('kw')).toBe('keyword');
    expect(routeKind('v:12')).toBe('vector');
    expect(routeKind('graph')).toBe('other');
  });
});
