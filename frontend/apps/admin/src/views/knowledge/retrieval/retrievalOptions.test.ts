import { describe, expect, it } from 'vitest';
import { hitScores, pageRange, routeKind, splitRoute } from './hitFormat';
import { requestedOptions } from './optionsSummary';
import { buildOptions, emptyOverrides, PARAM_SPECS, rewriteOn } from './retrievalOptions';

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

  it('sends the rewrite switch only once it was touched, and its model only when it may run', () => {
    const defaults = { rewrite_query: true } as Parameters<typeof rewriteOn>[1];
    expect(rewriteOn(emptyOverrides(), defaults)).toBe(true);
    expect(rewriteOn({ ...emptyOverrides(), rewrite_query: false }, defaults)).toBe(false);

    const model = { ...emptyOverrides(), query_model_or_route: '@chat' };
    expect(buildOptions(model)).toEqual({ rerank: true, query_model_or_route: '@chat' });
    expect(buildOptions({ ...model, rewrite_query: true })).toEqual({
      rerank: true,
      rewrite_query: true,
      query_model_or_route: '@chat',
    });
    expect(buildOptions({ ...model, rewrite_query: false })).toEqual({
      rerank: true,
      rewrite_query: false,
    });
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

describe('requestedOptions', () => {
  it('lists the filled parameters of a run, models included, in form order', () => {
    expect(requestedOptions(null)).toEqual([]);
    expect(
      requestedOptions({
        rerank: true,
        rerank_model_or_route: '@rerank',
        top_n: 3,
        rewrite_query: true,
        query_model_or_route: '@chat',
        tags: ['财务'],
        include_expired: false,
      }),
    ).toEqual([
      { key: 'rerank_model_or_route', value: '@rerank', model: true },
      { key: 'top_n', value: 3 },
      { key: 'rewrite_query', value: true },
      { key: 'query_model_or_route', value: '@chat', model: true },
      { key: 'tags', value: ['财务'] },
    ]);
    expect(requestedOptions({ rerank: false, rerank_threshold: 0.5 })).toEqual([
      { key: 'rerank', value: false },
    ]);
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

  it('names the keyword and vector routes, also of rewritten sub-queries', () => {
    expect(routeKind('kw')).toBe('keyword');
    expect(routeKind('v:12')).toBe('vector');
    expect(routeKind('graph')).toBe('other');
    expect(routeKind('kw#2')).toBe('keyword');
    expect(routeKind('v:12#3')).toBe('vector');
    expect(splitRoute('v:12#3')).toEqual({ base: 'v:12', subQuery: 3 });
    expect(splitRoute('kw')).toEqual({ base: 'kw', subQuery: null });
  });
});
