import { describe, expect, it } from 'vitest';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import { kbAllows, resolveTab, visibleTabs } from './tabs';

function kb(actions: string[], status: KnowledgeBaseOut['status'] = 'active'): KnowledgeBaseOut {
  return { id: 'kb1', name: '制度', status, my_actions: actions } as KnowledgeBaseOut;
}

const OWNER = ['view', 'use', 'edit', 'grant', 'transfer', 'delete'];

describe('knowledge detail tabs', () => {
  it('shows every tab to the owner, in a fixed order', () => {
    expect(visibleTabs(kb(OWNER))).toEqual([
      'documents',
      'hit-test',
      'eval',
      'terms',
      'settings',
      'spaces',
      'grants',
    ]);
  });

  it('hides settings and access from viewers', () => {
    expect(visibleTabs(kb(['view', 'use']))).toEqual([
      'documents',
      'hit-test',
      'eval',
      'terms',
      'spaces',
    ]);
  });

  it('leaves only the access tab to manage_any admins, who cannot read content', () => {
    expect(visibleTabs(kb(['grant', 'transfer', 'delete']))).toEqual(['grants']);
  });

  it('falls back to the first visible tab for unknown or hidden ?tab values', () => {
    const viewer = visibleTabs(kb(['view']));
    expect(resolveTab('eval', viewer)).toBe('eval');
    expect(resolveTab('settings', viewer)).toBe('documents');
    expect(resolveTab(undefined, viewer)).toBe('documents');
    expect(resolveTab('documents', ['grants'])).toBe('grants');
    expect(resolveTab('documents', [])).toBeUndefined();
  });

  it('allows only reading while the knowledge base is being deleted', () => {
    const deleting = kb(OWNER, 'deleting');
    expect(kbAllows(deleting, 'view')).toBe(true);
    expect(kbAllows(deleting, 'edit')).toBe(false);
    expect(kbAllows(deleting, 'delete')).toBe(false);
    expect(kbAllows(kb(['view']), 'edit')).toBe(false);
    expect(kbAllows(kb(OWNER), 'edit')).toBe(true);
  });
});
