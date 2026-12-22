import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type DocumentOut, importFaq } from '@/api/knowledgeDocuments';
import { findByText, flush, mount, typeInto, unmountAll } from '@/testing';
import FaqImportDialog from './FaqImportDialog.vue';

vi.mock('@/api/knowledgeDocuments', async (original) => ({
  ...(await original<typeof import('@/api/knowledgeDocuments')>()),
  importFaq: vi.fn(),
}));

// 上限调小，免得为了测截断渲染 500 行
vi.mock('../limits', async (original) => ({
  ...(await original<typeof import('../limits')>()),
  FAQ_ITEMS_MAX: 3,
}));

const SHEET = '问题\t答案\t相似问法\t分类\n如何报销\t走审批\t怎么报销\t财务\n如何请假\t\t\t人事\n';

function questions(): string[] {
  return [...document.querySelectorAll<HTMLInputElement>('input[name="faq_question"]')].map(
    (input) => input.value,
  );
}

async function paste(text: string): Promise<void> {
  typeInto(document.querySelector<HTMLTextAreaElement>('textarea[name="faq_paste"]')!, text);
  await flush();
  findByText('解析')?.click();
  await flush();
}

function messages(): string {
  return [...document.querySelectorAll('.el-message')].map((el) => el.textContent).join(' ');
}

describe('FaqImportDialog', () => {
  beforeEach(() => {
    vi.mocked(importFaq)
      .mockReset()
      .mockResolvedValue({ id: 'd-faq' } as DocumentOut);
  });

  afterEach(unmountAll);

  it('parses a pasted sheet into rows to review and imports the complete ones', async () => {
    const onImported = vi.fn();
    mount(FaqImportDialog, { kbId: 'kb1', modelValue: true, onImported });
    await flush();
    await paste(SHEET);

    expect(questions()).toEqual(['如何报销', '如何请假']);
    expect(messages()).toContain('解析出 2 条');
    expect(document.querySelector<HTMLTextAreaElement>('textarea[name="faq_paste"]')?.value).toBe(
      '',
    );
    findByText('导入')?.click();
    await vi.waitFor(() =>
      expect(importFaq).toHaveBeenCalledWith('kb1', {
        name: 'FAQ',
        tags: [],
        items: [
          {
            category: '财务',
            question: '如何报销',
            answer: '走审批',
            similar_questions: ['怎么报销'],
          },
        ],
      }),
    );
    expect(onImported).toHaveBeenCalledWith({ id: 'd-faq' });
  });

  it('reads a CSV file into the same rows', async () => {
    mount(FaqImportDialog, { kbId: 'kb1', modelValue: true });
    await flush();
    const input = document.querySelector<HTMLInputElement>('input[name="faq_csv"]')!;
    // jsdom 的 File 没有 arrayBuffer()，给一个只带它的文件
    const bytes = new TextEncoder().encode('问题,答案\n"多行,问题",答案一\n');
    const file = { name: 'faq.csv', arrayBuffer: async () => bytes.buffer };
    Object.defineProperty(input, 'files', { configurable: true, value: [file] });
    input.dispatchEvent(new Event('change'));
    await vi.waitFor(() => expect(questions()).toEqual(['多行,问题']));
  });

  it('keeps the rows typed by hand and drops what goes over the limit', async () => {
    mount(FaqImportDialog, { kbId: 'kb1', modelValue: true });
    await flush();
    typeInto(document.querySelector<HTMLInputElement>('input[name="faq_question"]')!, '手填');
    await flush();
    await paste('甲\t1\n乙\t2\n丙\t3\n');

    expect(questions()).toEqual(['手填', '甲', '乙']);
    expect(messages()).toContain('超过 3 条，只保留前 3 条');
  });

  it('says so when nothing could be parsed', async () => {
    mount(FaqImportDialog, { kbId: 'kb1', modelValue: true });
    await flush();
    await paste('问题\t答案\n');
    expect(messages()).toContain('没有可导入的问答');
    expect(questions()).toEqual(['']);
  });

  it('shows why the backend refused the items', async () => {
    vi.mocked(importFaq).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'bad',
        status: 400,
        code: 'FAQ_ITEMS_INVALID',
      }),
    );
    mount(FaqImportDialog, { kbId: 'kb1', modelValue: true });
    await flush();
    await paste('如何报销\t走审批\n');
    findByText('导入')?.click();
    await vi.waitFor(() => expect(messages()).toContain('问答数据不合法'));
  });
});
