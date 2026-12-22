import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getKbUsage, type KbUsageOut, type KnowledgeBaseOut } from '@/api/knowledge';
import { findByText, flush, mount, unmountAll } from '@/testing';
import KbReadouts from './KbReadouts.vue';

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  getKbUsage: vi.fn(),
}));

function kb(overrides: Partial<KnowledgeBaseOut> = {}): KnowledgeBaseOut {
  return {
    id: 'kb1',
    name: '制度库',
    status: 'active',
    space_id: 1,
    document_count: 12,
    paragraph_count: 80,
    chunk_count: 345,
    question_count: 9,
    storage_bytes: 2048,
    processing_count: 0,
    failed_count: 0,
    last_eval: null,
    my_actions: ['view', 'use'],
    ...overrides,
  } as KnowledgeBaseOut;
}

function purpose(name: string | null, cost: number, calls: number) {
  return { purpose: name, cost_cny: cost, calls };
}

function usage(cost: number, rows: ReturnType<typeof purpose>[] = []): KbUsageOut {
  return { cost_cny: cost, calls: 0, by_purpose: rows } as unknown as KbUsageOut;
}

function readings(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.kb-readouts__reading, .kb-usage')].map(
    (item) => item.textContent?.replace(/\s+/g, '') ?? '',
  );
}

describe('KbReadouts', () => {
  beforeEach(() => {
    vi.mocked(getKbUsage).mockResolvedValue(usage(0.42));
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('shows the counts, storage and 30-day cost, without metrics before any evaluation', async () => {
    const { root } = mount(KbReadouts, { kb: kb() });
    await flush();

    expect(getKbUsage).toHaveBeenCalledWith(
      'kb1',
      { days: 30, document_id: undefined },
      expect.any(AbortSignal),
    );
    expect(readings(root)).toEqual([
      '文档12',
      '段落80',
      '分块345',
      '关联问题9',
      '存储2KB',
      '近30天花费0.42元',
    ]);
    expect(root.textContent).not.toContain('Recall');
  });

  it('adds Recall@5 and MRR once the knowledge base has been evaluated', async () => {
    const last_eval = {
      recall_at_5: 0.8333,
      mrr: 0.71234,
      case_count: 12,
      evaluated_count: 12,
      space_id: 1,
      ran_at: '2026-12-20T08:00:00Z',
    };
    const { root } = mount(KbReadouts, { kb: kb({ last_eval }) });
    await flush();
    expect(readings(root)).toEqual(expect.arrayContaining(['Recall@583.3%', 'MRR0.712']));
  });

  it('lists the cost by purpose, most expensive first, on hover', async () => {
    vi.mocked(getKbUsage).mockResolvedValue(
      usage(0.5, [
        purpose('hit_test', 0.12, 3),
        purpose('ingest_embed', 0.3, 12),
        purpose(null, 0.05, 1),
        purpose('brand_new', 0.03, 2),
      ]),
    );
    const { root } = mount(KbReadouts, { kb: kb() });
    await flush();
    root.querySelector('.kb-usage')?.dispatchEvent(new MouseEvent('mouseenter'));

    const lines = await vi.waitFor(() => {
      const found = [...document.querySelectorAll('.kb-usage__row')];
      expect(found).toHaveLength(4);
      return found.map((row) => row.textContent?.replace(/\s+/g, ''));
    });
    expect(lines).toEqual([
      '入库向量化0.3元12次',
      '命中测试0.12元3次',
      '未标注0.05元1次',
      'brand_new0.03元2次',
    ]);
  });

  it('flags failed and processing documents and asks to show them', async () => {
    const onShowDocuments = vi.fn();
    mount(KbReadouts, { kb: kb({ failed_count: 2, processing_count: 1 }), onShowDocuments });
    await flush();

    findByText('失败 2')?.click();
    findByText('处理中 1')?.click();
    expect(onShowDocuments.mock.calls).toEqual([['failed'], ['processing']]);
  });

  it('leaves out the cost and the jump for people who cannot view the documents', async () => {
    const { root } = mount(KbReadouts, {
      kb: kb({ my_actions: ['grant', 'delete'], failed_count: 1, status: 'deleting' }),
    });
    await flush();

    expect(getKbUsage).not.toHaveBeenCalled();
    expect(root.textContent).not.toContain('近 30 天花费');
    expect(root.querySelector('.el-tag')?.textContent?.trim()).toBe('删除中');
    expect((findByText('失败 1') as HTMLButtonElement | undefined)?.disabled).toBe(true);
  });

  it('shows a placeholder when the cost cannot be loaded', async () => {
    vi.mocked(getKbUsage).mockRejectedValue(new TypeError('Failed to fetch'));
    const { root } = mount(KbReadouts, { kb: kb() });
    await flush();
    expect(readings(root).at(-1)).toBe('近30天花费—');
  });
});
