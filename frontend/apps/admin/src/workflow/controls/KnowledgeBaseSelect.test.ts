import { afterEach, describe, expect, it, vi } from 'vitest';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import { flush, mount, unmountAll } from '@/testing';
import KnowledgeBaseSelect from './KnowledgeBaseSelect.vue';

const listKnowledgeBases = vi.fn();
const getKnowledgeBase = vi.fn();

vi.mock('@/api/knowledge', async (original) => ({
  ...(await original<typeof import('@/api/knowledge')>()),
  listKnowledgeBases: (...args: unknown[]) => listKnowledgeBases(...args),
  getKnowledgeBase: (...args: unknown[]) => getKnowledgeBase(...args),
}));

function kb(id: string, name: string, actions: string[] = ['view', 'use']): KnowledgeBaseOut {
  return { id, name, status: 'active', my_actions: actions } as unknown as KnowledgeBaseOut;
}

function page(items: KnowledgeBaseOut[]) {
  return { items, next_cursor: null };
}

const LABEL = '知识库';

function setup(modelValue: string[]) {
  const onUpdate = vi.fn();
  const mounted = mount(KnowledgeBaseSelect, {
    modelValue,
    placeholder: LABEL,
    'onUpdate:modelValue': onUpdate,
  });
  return { ...mounted, onUpdate };
}

function input(): HTMLInputElement | null {
  return document.querySelector<HTMLInputElement>(`input[aria-label="${LABEL}"]`);
}

function items(): HTMLElement[] {
  const list = document.getElementById(input()?.getAttribute('aria-controls') ?? '');
  return [...(list?.querySelectorAll<HTMLElement>('.el-select-dropdown__item') ?? [])];
}

function tags(): string[] {
  return [...document.querySelectorAll('.el-select__tags-text')].map(
    (tag) => tag.textContent?.trim() ?? '',
  );
}

describe('KnowledgeBaseSelect', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('lists only usable bases, searching by name', async () => {
    listKnowledgeBases.mockResolvedValue(page([kb('kb-1', '制度'), kb('kb-2', '产品')]));
    setup([]);
    await flush();
    expect(listKnowledgeBases).toHaveBeenLastCalledWith(
      { q: undefined, action: 'use', limit: 50 },
      expect.any(AbortSignal),
    );
    input()?.closest('.el-select')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
    await flush();
    expect(items().map((item) => item.textContent?.trim())).toEqual(['制度', '产品']);
  });

  it('adds a picked base to the selection', async () => {
    listKnowledgeBases.mockResolvedValue(page([kb('kb-1', '制度'), kb('kb-2', '产品')]));
    const { onUpdate } = setup(['kb-1']);
    await flush();
    input()?.closest('.el-select')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
    await flush();
    items()
      .find((item) => item.textContent?.trim() === '产品')
      ?.click();
    expect(onUpdate).toHaveBeenLastCalledWith(['kb-1', 'kb-2']);
  });

  it('keeps selected bases that cannot be used: name when visible, id when gone, marked red', async () => {
    listKnowledgeBases.mockResolvedValue(page([kb('kb-1', '制度')]));
    getKnowledgeBase.mockImplementation((id: string) =>
      id === 'kb-view'
        ? Promise.resolve(kb(id, '只能看', ['view']))
        : Promise.reject(new Error('404')),
    );
    const { root } = setup(['kb-1', 'kb-view', 'kb-gone']);
    await flush();
    await flush();
    expect(getKnowledgeBase.mock.calls.map(([id]) => id)).toEqual(['kb-view', 'kb-gone']);
    expect(tags()).toEqual(['制度', '只能看', 'kb-gone']);
    expect(root.querySelector('.knowledge-base-select.is-unusable')).not.toBeNull();
  });

  it('is not red when every selected base is usable', async () => {
    listKnowledgeBases.mockResolvedValue(page([kb('kb-1', '制度')]));
    const { root } = setup(['kb-1']);
    await flush();
    expect(getKnowledgeBase).not.toHaveBeenCalled();
    expect(root.querySelector('.knowledge-base-select.is-unusable')).toBeNull();
  });
});
