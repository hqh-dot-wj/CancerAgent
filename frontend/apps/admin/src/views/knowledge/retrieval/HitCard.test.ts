import { afterEach, describe, expect, it } from 'vitest';
import type { HitOut } from '@/api/knowledgeRetrieval';
import { findByText, flush, mount, unmountAll } from '@/testing';
import HitCard from './HitCard.vue';

const MATCHED = '命中的这一块讲电池更换。';

function hit(overrides: Partial<HitOut> = {}): HitOut {
  return {
    paragraph_id: 'p1',
    document_id: 'd1',
    document_name: '手册.pdf',
    title_path: ['维护'],
    content: `开头一段说明。${MATCHED}结尾的注意事项。`,
    page_start: 3,
    page_end: 3,
    chunk_ids: ['c2'],
    token_count: 30,
    scores: { rrf: 0.03, rerank: null, vector_distance: null },
    ...overrides,
  };
}

function contentOf(root: HTMLElement): string {
  return root.querySelector('.hit-card__content')?.textContent?.trim() ?? '';
}

afterEach(unmountAll);

describe('HitCard', () => {
  it('shows the matched chunk first and the whole paragraph on expand', async () => {
    const { root } = mount(HitCard, { hit: hit({ matched_chunks: [MATCHED] }) });
    await flush();
    expect(contentOf(root)).toBe(`…${MATCHED}…`);
    findByText('展开', 'button', root)?.click();
    await flush();
    expect(contentOf(root)).toBe(hit().content);
    expect(root.querySelector('.hit-card__match')?.textContent).toBe(MATCHED);
    findByText('收起', 'button', root)?.click();
    await flush();
    expect(contentOf(root)).toBe(`…${MATCHED}…`);
  });

  it('keeps short paragraphs as they are', async () => {
    const { root } = mount(HitCard, { hit: hit() });
    await flush();
    expect(contentOf(root)).toBe(hit().content);
    expect(findByText('展开', 'button', root)).toBeUndefined();
    expect(root.querySelector('.hit-card__match')).toBeNull();
  });
});
