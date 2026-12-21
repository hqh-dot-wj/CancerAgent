import { describe, expect, it } from 'vitest';
import { model } from '../shared/fixtures';
import {
  clampDims,
  dimsMax,
  embeddingModels,
  spaceCreateInput,
  spaceFormOf,
  spaceFormReady,
} from './spaceForm';

describe('spaceForm', () => {
  it('starts with a vector space, model version v1 and no dimensions', () => {
    expect(spaceFormOf()).toEqual({
      name: '',
      modelId: '',
      dims: null,
      vectorType: 'vector',
      modelVersion: 'v1',
    });
    expect(spaceFormReady(spaceFormOf())).toBe(false);
    expect(spaceFormReady({ ...spaceFormOf(), name: '通用', modelId: 'emb' })).toBe(true);
    expect(
      spaceFormReady({ ...spaceFormOf(), name: '通用', modelId: 'emb', modelVersion: ' ' }),
    ).toBe(false);
  });

  it('only offers enabled embedding models', () => {
    const embed = model('e1', { category: 'embedding' });
    const off = model('e2', { category: 'embedding', status: 'disabled' });
    expect(embeddingModels([model('c1'), embed, off])).toEqual([embed]);
  });

  it('limits the dimensions by vector type like the backend index', () => {
    expect(dimsMax('vector')).toBe(2000);
    expect(dimsMax('halfvec')).toBe(4000);
    expect(clampDims(3072, 'vector')).toBe(2000);
    expect(clampDims(3072, 'halfvec')).toBe(3072);
    expect(clampDims(null, 'vector')).toBeNull();
  });

  it('sends the default dimensions when left empty', () => {
    const form = { ...spaceFormOf(), name: ' 通用 ', modelId: 'emb', modelVersion: ' 2025-06 ' };
    expect(spaceCreateInput(form)).toEqual({
      name: '通用',
      model_id: 'emb',
      dims: 1024,
      vector_type: 'vector',
      model_version: '2025-06',
      input_format: 'passage_query',
    });
    expect(spaceCreateInput({ ...form, dims: 3072, vectorType: 'halfvec' })).toMatchObject({
      dims: 3072,
      vector_type: 'halfvec',
    });
  });
});
