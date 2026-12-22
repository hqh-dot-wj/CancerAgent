import { describe, expect, it } from 'vitest';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import { CHUNK_FIELDS, chunkOrderValid, chunkRange, type ChunkKey } from './numberFields';
import {
  rewriteModelMissing,
  settingsComplete,
  settingsFormOf,
  settingsPatch,
} from './settingsForm';

const CHUNK_POLICY = {
  paragraph_max_chars: 1500,
  chunk_min_chars: 100,
  chunk_max_chars: 600,
  overlap_sentences: 1,
};

const RETRIEVAL = {
  top_n: 5,
  candidates_per_route: 50,
  rerank_candidates: 40,
  rrf_k: 60,
  vector_weight: 1,
  keyword_weight: 1,
  token_budget: 3000,
  neighbor_window: 0,
  rewrite_query: false,
};

function kb(overrides: Partial<KnowledgeBaseOut> = {}): KnowledgeBaseOut {
  return {
    id: 'kb1',
    name: '制度',
    description: null,
    owner_id: 'u-me',
    status: 'active',
    space_id: 1,
    pending_space_id: null,
    previous_space_id: null,
    parse_mode: 'auto',
    allow_external_parse: false,
    ocr_model_or_route: null,
    rerank_model_or_route: '@rerank',
    figure_mode: 'off',
    figure_model_or_route: null,
    figure_max_per_document: 50,
    chunk_policy: CHUNK_POLICY,
    retrieval_defaults: RETRIEVAL,
    access_controlled: false,
    document_count: 3,
    chunk_count: 30,
    paragraph_count: 12,
    question_count: 0,
    storage_bytes: 4096,
    processing_count: 0,
    failed_count: 0,
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-02T00:00:00Z',
    my_actions: ['view', 'edit'],
    ...overrides,
  };
}

function field(key: ChunkKey) {
  const found = CHUNK_FIELDS.find((item) => item.key === key);
  if (!found) {
    throw new Error(key);
  }
  return found;
}

describe('settingsPatch', () => {
  it('is empty when nothing changed, with missing nullable fields read as null', () => {
    const base = kb();
    expect(settingsPatch(settingsFormOf(base), base)).toEqual({});
  });

  it('sends only the fields that changed', () => {
    const base = kb({ description: '旧描述' });
    const form = settingsFormOf(base);
    form.name = ' 新名称 ';
    form.allow_external_parse = true;
    form.rerank_model_or_route = null;
    expect(settingsPatch(form, base)).toEqual({
      name: '新名称',
      allow_external_parse: true,
      rerank_model_or_route: null,
    });
  });

  it('reads the image understanding settings and sends only what changed', () => {
    const base = kb({
      allow_external_parse: true,
      figure_mode: 'describe',
      figure_model_or_route: '@vision',
      figure_max_per_document: 120,
    });
    const form = settingsFormOf(base);
    expect(form).toMatchObject({
      figure_mode: 'describe',
      figure_model_or_route: '@vision',
      figure_max_per_document: 120,
    });
    expect(settingsPatch(form, base)).toEqual({});

    form.figure_max_per_document = 30;
    expect(settingsPatch(form, base)).toEqual({ figure_max_per_document: 30 });
    form.figure_model_or_route = null;
    form.figure_mode = 'off';
    expect(settingsPatch(form, base)).toEqual({
      figure_mode: 'off',
      figure_model_or_route: null,
      figure_max_per_document: 30,
    });
  });

  it('clears the description with null and ignores whitespace-only edits', () => {
    const base = kb({ description: '旧描述' });
    const form = settingsFormOf(base);
    form.description = '   ';
    expect(settingsPatch(form, base)).toEqual({ description: null });
    expect(settingsPatch({ ...settingsFormOf(kb()), description: '  ' }, kb())).toEqual({});
  });

  it('sends a whole policy object when one of its values changed', () => {
    const base = kb();
    const form = settingsFormOf(base);
    form.chunk_policy = { ...form.chunk_policy, chunk_max_chars: 800 };
    form.retrieval_defaults = { ...form.retrieval_defaults, rerank_threshold: 0.3 };
    expect(settingsPatch(form, base)).toEqual({
      chunk_policy: { ...CHUNK_POLICY, chunk_max_chars: 800 },
      retrieval_defaults: {
        ...RETRIEVAL,
        rerank_threshold: 0.3,
        max_vector_distance: null,
        neighbor_window: 0,
      },
    });
  });
});

describe('query rewriting', () => {
  it('sends the switch inside the retrieval defaults and the model on its own', () => {
    const base = kb();
    const form = settingsFormOf(base);
    expect(form).toMatchObject({ rewrite_query: false, query_model_or_route: null });
    form.rewrite_query = true;
    form.query_model_or_route = '@chat';
    expect(settingsPatch(form, base)).toEqual({
      query_model_or_route: '@chat',
      retrieval_defaults: {
        ...RETRIEVAL,
        rewrite_query: true,
        rerank_threshold: null,
        max_vector_distance: null,
      },
    });
  });

  it('keeps the switch when only a number changes, and needs a model once it is on', () => {
    const base = kb({
      query_model_or_route: '@chat',
      retrieval_defaults: { ...RETRIEVAL, rewrite_query: true },
    });
    const form = settingsFormOf(base);
    form.retrieval_defaults = { ...form.retrieval_defaults, top_n: 8 };
    expect(settingsPatch(form, base).retrieval_defaults?.rewrite_query).toBe(true);
    expect(rewriteModelMissing(form)).toBe(false);
    expect(rewriteModelMissing({ ...form, query_model_or_route: null })).toBe(true);
    expect(rewriteModelMissing({ ...form, rewrite_query: false, query_model_or_route: null })).toBe(
      false,
    );
  });
});

describe('settingsComplete', () => {
  it('needs a name, every required number and the chunk order', () => {
    const form = settingsFormOf(kb());
    expect(settingsComplete(form)).toBe(true);
    expect(settingsComplete({ ...form, name: ' ' })).toBe(false);
    expect(
      settingsComplete({
        ...form,
        retrieval_defaults: { ...form.retrieval_defaults, top_n: null },
      }),
    ).toBe(false);
    expect(
      settingsComplete({
        ...form,
        retrieval_defaults: { ...form.retrieval_defaults, max_vector_distance: null },
      }),
    ).toBe(true);
    expect(
      settingsComplete({ ...form, chunk_policy: { ...form.chunk_policy, chunk_min_chars: 600 } }),
    ).toBe(false);
  });
});

describe('chunkRange', () => {
  const values = { ...CHUNK_POLICY };

  it('keeps chunk_min < chunk_max ≤ paragraph_max through the controls', () => {
    expect(chunkRange(values, field('chunk_min_chars'))).toEqual({ min: 20, max: 599 });
    expect(chunkRange(values, field('chunk_max_chars'))).toEqual({ min: 101, max: 1500 });
    expect(chunkRange(values, field('paragraph_max_chars'))).toEqual({ min: 600, max: 8000 });
    expect(chunkRange(values, field('overlap_sentences'))).toEqual({ min: 0, max: 5 });
  });

  it('does not narrow by a cleared value and never gives max below min', () => {
    expect(chunkRange({ ...values, chunk_max_chars: null }, field('chunk_min_chars'))).toEqual({
      min: 20,
      max: 2000,
    });
    const crossed = {
      ...values,
      chunk_min_chars: 2000,
      chunk_max_chars: null,
      paragraph_max_chars: 200,
    };
    expect(chunkRange(crossed, field('chunk_max_chars'))).toEqual({ min: 2001, max: 2001 });
    expect(chunkOrderValid(crossed)).toBe(false);
  });
});
