import { afterEach, describe, expect, it } from 'vitest';
import type { RetrievalDefaults } from '@/api/knowledge';
import type { RetrievalTraceOut } from '@/api/knowledgeRetrieval';
import { flush, mount, probeTableColumns, unmountAll } from '@/testing';
import TraceDetail from './TraceDetail.vue';

const DEFAULTS: RetrievalDefaults = {
  top_n: 5,
  vector_weight: 1,
  keyword_weight: 1,
  rrf_k: 60,
  candidates_per_route: 50,
  rerank_candidates: 40,
  rerank_threshold: 0.3,
  max_vector_distance: null,
  token_budget: 3000,
  neighbor_window: 0,
  rewrite_query: false,
};

const OPTIONS: RetrievalTraceOut['options'] = {
  ...DEFAULTS,
  rerank: true,
  tags: [],
  include_expired: false,
  rewrite_query: false,
};

function trace(patch: Partial<RetrievalTraceOut> = {}): RetrievalTraceOut {
  return {
    query_terms: ['年假'],
    options: OPTIONS,
    routes: [],
    rerank: null,
    candidates: [],
    total_ms: 88,
    ...patch,
  };
}

function open(current: RetrievalTraceOut) {
  return mount(TraceDetail, { trace: current, defaults: DEFAULTS });
}

function joined(item: Element): string {
  return [...item.children].map((part) => part.textContent?.replace(/\s+/g, ' ').trim()).join(' ');
}

/** 每项事实「名称 值」 */
function facts(root: HTMLElement, selector = '.trace-detail__fact'): string[] {
  return [...root.querySelectorAll(selector)].map(joined);
}

function rewriteFacts(root: HTMLElement): string[] {
  return facts(root, '.trace-rewrite__fact');
}

describe('TraceDetail', () => {
  afterEach(unmountAll);

  it('lists only the parameters that differ from the knowledge base defaults', async () => {
    const { root } = open(
      trace({
        options: {
          ...OPTIONS,
          rerank: false,
          rerank_threshold: 0.8,
          top_n: 3,
          max_vector_distance: 0.5,
          tags: ['财务', '制度'],
          include_expired: true,
        },
      }),
    );
    await flush();
    const tags = [...root.querySelectorAll('.trace-detail__fact .el-tag--warning')].map((tag) =>
      tag.textContent?.replace(/\s+/g, ' ').trim(),
    );
    // 重排关了，重排阈值不算数，不列
    expect(tags).toEqual([
      '重排 关',
      '返回条数 3',
      '最大向量距离 0.5',
      '标签 财务、制度',
      '包含过期文档 开',
    ]);
    unmountAll();

    const plain = open(trace());
    await flush();
    expect(facts(plain.root).some((fact) => fact.startsWith('非默认参数'))).toBe(false);
  });

  it('shows the token budget used, the neighbor fill time and the total time', async () => {
    const { root } = open(trace({ budget: { limit: 3000, used: 1820 }, neighbor_ms: 12.5 }));
    await flush();
    expect(facts(root)).toEqual(
      expect.arrayContaining([
        'token 预算 已用 1820 / 3000',
        '邻段补全耗时 12.5 ms',
        '总耗时 88 ms',
      ]),
    );
  });

  it('leaves out what the backend did not report, and names the routes of sub-queries', async () => {
    const { root } = open(
      trace({
        routes: [
          {
            route: 'kw#2',
            space_id: null,
            kb_ids: ['kb1'],
            exact_scan: null,
            candidates: 4,
            embed_ms: null,
            sql_ms: 1.5,
            error: null,
          },
        ],
      }),
    );
    await flush();
    expect(root.querySelector('.el-table__body td')?.textContent?.trim()).toBe('关键词 · 子查询 2');
    const text = facts(root).join(' | ');
    expect(text).not.toContain('token 预算');
    expect(text).not.toContain('邻段补全耗时');
    expect(root.querySelector('.trace-rewrite')).toBeNull();
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('shows the rewrite model, time and the queries it produced', async () => {
    const { root } = open(
      trace({
        rewrite: { model_or_route: '@chat', resolved_model: null, ms: 320, degraded: null },
        rewritten_queries: ['年假天数', '年假怎么算'],
      }),
    );
    await flush();
    const rewrite = root.querySelector('.trace-rewrite')?.textContent?.replace(/\s+/g, ' ') ?? '';
    expect(rewrite).toContain('改写');
    expect(rewrite).toContain('正常');
    expect(rewrite).toContain('@chat');
    expect(rewrite).toContain('320 ms');
    expect(rewrite).toContain('年假天数');
    expect(rewrite).toContain('年假怎么算');
  });

  it('says why a rewrite did not take effect', async () => {
    const { root } = open(
      trace({ rewrite: { model_or_route: null, degraded: 'no_model', ms: null } }),
    );
    await flush();
    expect(root.querySelector('.trace-rewrite__heading')?.textContent).toContain('已降级');
    expect(rewriteFacts(root)).toContain('降级原因 未配置改写模型');
    unmountAll();

    const failed = open(
      trace({
        rewrite: {
          model_or_route: '@chat',
          degraded: 'error',
          error: 'REWRITE_INVALID_OUTPUT',
          ms: 15,
        },
      }),
    );
    await flush();
    expect(rewriteFacts(failed.root)).toContain('降级原因 出错 · 改写结果不合法');
  });
});
