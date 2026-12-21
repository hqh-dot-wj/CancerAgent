import { afterEach, describe, expect, it, vi } from 'vitest';
import { setI18nLocale } from '@/plugins/i18n';
import { flush, mount, unmountAll } from '@/testing';
import DocumentStatusTag from './DocumentStatusTag.vue';

const FIGURE_STAGE = { status: 'processing', stage: 'figure' } as const;

function tag(root: HTMLElement): HTMLElement | null {
  return root.querySelector<HTMLElement>('.document-status');
}

describe('DocumentStatusTag', () => {
  afterEach(() => {
    unmountAll();
    setI18nLocale('zh-CN');
  });

  it('names the image recognition stage while processing', async () => {
    const { root } = mount(DocumentStatusTag, { document: FIGURE_STAGE });
    await flush();
    expect(tag(root)?.textContent?.trim()).toBe('处理中 · 图片识别');
  });

  it('names the image recognition stage in English', async () => {
    setI18nLocale('en');
    const { root } = mount(DocumentStatusTag, { document: FIGURE_STAGE });
    await flush();
    expect(tag(root)?.textContent?.trim()).toBe('Processing · Image recognition');
  });

  it('explains on hover that image recognition did not finish', async () => {
    const { root } = mount(DocumentStatusTag, {
      document: { status: 'failed', stage: 'figure', error_code: 'FIGURE_FAILED' },
    });
    await flush();
    const trigger = tag(root);
    expect(trigger?.textContent?.trim()).toBe('失败');
    expect(trigger?.classList.contains('is-explained')).toBe(true);

    trigger?.dispatchEvent(new MouseEvent('mouseenter'));
    await vi.waitFor(() =>
      expect(document.querySelector('.document-status__reason')?.textContent).toBe(
        '图片识别未完成',
      ),
    );
  });
});
