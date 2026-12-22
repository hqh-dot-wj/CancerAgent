import { describe, expect, it } from 'vitest';
import { model } from '../shared/fixtures';
import {
  aliasIssue,
  fullAlias,
  moveItem,
  routeCreateInput,
  routeFormOf,
  routeFormReady,
  routeModelChoices,
  sanitizeAliasBody,
  withCategory,
  withPrimary,
} from './routeForm';

/** 与后端 ModelRouteCreateIn.alias 的 pattern 相同 */
const BACKEND_PATTERN = /^@[a-z0-9][a-z0-9._/-]*$/;

describe('routeForm', () => {
  it('keeps only lowercase letters, digits and ._/- in the alias', () => {
    expect(sanitizeAliasBody('OCR')).toBe('ocr');
    expect(sanitizeAliasBody('default/Chat v2')).toBe('default/chatv2');
    expect(sanitizeAliasBody('a_b.c-d/e')).toBe('a_b.c-d/e');
    expect(sanitizeAliasBody('@知识库!ocr')).toBe('ocr');
  });

  it('requires the alias to start with a lowercase letter or a digit', () => {
    expect(aliasIssue('')).toBe('');
    expect(aliasIssue('ocr')).toBe('');
    expect(aliasIssue('9b')).toBe('');
    expect(aliasIssue('-ocr')).toBe('start');
    expect(aliasIssue('/ocr')).toBe('start');
    expect(aliasIssue('.ocr')).toBe('start');
    expect(aliasIssue('_ocr')).toBe('start');
  });

  it('produces aliases the backend pattern accepts', () => {
    for (const raw of ['OCR', 'default/chat', 'rerank.v2', 'a_b', 'X Y Z']) {
      const body = sanitizeAliasBody(raw);
      expect(aliasIssue(body)).toBe('');
      expect(fullAlias(body)).toMatch(BACKEND_PATTERN);
    }
  });

  it('offers enabled models of the chosen category only', () => {
    const ocr = model('o1', { category: 'ocr_doc' });
    const off = model('o2', { category: 'ocr_doc', status: 'disabled' });
    const chat = model('c1');
    expect(routeModelChoices([ocr, off, chat], 'ocr_doc')).toEqual([ocr]);
    expect(routeModelChoices([ocr, off, chat], '')).toEqual([]);
  });

  it('clears the models when the category changes and keeps the primary out of the others', () => {
    const form = { ...routeFormOf(), category: 'llm' as const, primaryModelId: 'a' };
    const withFallbacks = { ...form, economyModelId: 'e', fallbackIds: ['b', 'c'] };
    expect(withCategory(withFallbacks, 'llm')).toBe(withFallbacks);
    expect(withCategory(withFallbacks, 'rerank')).toMatchObject({
      category: 'rerank',
      primaryModelId: '',
      economyModelId: '',
      fallbackIds: [],
    });
    expect(withPrimary(withFallbacks, 'b')).toMatchObject({
      primaryModelId: 'b',
      economyModelId: 'e',
      fallbackIds: ['c'],
    });
    expect(withPrimary(withFallbacks, 'e')).toMatchObject({ economyModelId: '' });
  });

  it('moves a fallback to a new position', () => {
    expect(moveItem(['a', 'b', 'c'], 0, 2)).toEqual(['b', 'c', 'a']);
    expect(moveItem(['a', 'b', 'c'], 2, 0)).toEqual(['c', 'a', 'b']);
    expect(moveItem(['a', 'b', 'c'], 1, 1)).toEqual(['a', 'b', 'c']);
    expect(moveItem(['a', 'b'], 0, -1)).toEqual(['a', 'b']);
    expect(moveItem(['a', 'b'], 2, 0)).toEqual(['a', 'b']);
  });

  it('builds the request body with the @ prefix and the fallback order', () => {
    const form = {
      ...routeFormOf(),
      aliasBody: 'ocr',
      category: 'ocr_doc' as const,
      primaryModelId: 'p',
      fallbackIds: ['f2', 'f1'],
    };
    expect(routeFormReady(routeFormOf())).toBe(false);
    expect(routeFormReady(form)).toBe(true);
    expect(routeFormReady({ ...form, aliasBody: '-ocr' })).toBe(false);
    expect(routeCreateInput(form)).toEqual({
      alias: '@ocr',
      category: 'ocr_doc',
      primary_model_id: 'p',
      fallback_model_ids: ['f2', 'f1'],
      max_data_residency: 'domestic',
    });
  });

  it('sends the economy model and the description only when filled in', () => {
    const form = {
      ...routeFormOf(),
      aliasBody: 'chat',
      category: 'llm' as const,
      primaryModelId: 'p',
      economyModelId: 'e',
      description: '  默认对话  ',
    };
    expect(routeCreateInput(form)).toMatchObject({
      economy_model_id: 'e',
      description: '默认对话',
    });
    const blank = routeCreateInput({ ...form, economyModelId: '', description: ' ' });
    expect(blank).not.toHaveProperty('economy_model_id');
    expect(blank).not.toHaveProperty('description');
  });
});
