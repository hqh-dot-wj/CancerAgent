import { flushPromises } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { FileEntry } from '@/api/types';
import {
  type ApiCall,
  type ApiStub,
  clickButton,
  findButton,
  makeCheck,
  makeVersion,
  openPage,
  type Page,
  pageText,
  Problem,
  REVIEWER,
  stubApi,
  waitFor,
} from '@/testing';

const PATH = '/packages/com.example/douyin-publisher/versions/1.2.0';
const FILE = `GET ${PATH}/file`;
const GUIDE = 'skills/douyin-publisher/SKILL.md';
const BIG = 'skills/douyin-publisher/references/cities.csv';
const FILES: FileEntry[] = [
  { path: 'README.md', size: 40, is_text: true },
  { path: 'manifest.json', size: 900, is_text: true },
  { path: GUIDE, size: 120, is_text: true },
  { path: BIG, size: 1_500_000, is_text: true },
];
/** 太大的文件默认只给开头一段，这里正好截在第 3 行中间 */
const HEAD = '一\n二\n三';
const WHOLE = `一\n二\n三三三\n${'后面的\n'.repeat(97)}`;

function readFile({ query }: ApiCall) {
  const path = query.get('path') ?? '';
  const size = FILES.find((file) => file.path === path)?.size ?? 0;
  if (path !== BIG) {
    return { path, size, is_text: true, text: `${path} 的内容`, truncated: false };
  }
  const full = query.get('full') === 'true';
  return { path, size, is_text: true, text: full ? WHOLE : HEAD, truncated: !full };
}

async function openFiles(query = ''): Promise<Page & { api: ApiStub }> {
  const finding = { rule: 'url', level: 'warning', message: '有外部链接', file: BIG } as const;
  const findings = [5, 80].map((line) => ({ ...finding, line }));
  const api = stubApi({
    [`GET ${PATH}`]: makeVersion({ checks: [makeCheck({ checker: 'text', findings })] }),
    [`GET ${PATH}/changes`]: { base_version: null, permissions: [], files: [] },
    [`GET ${PATH}/files`]: FILES,
    [FILE]: readFile,
  });
  const page = await openPage(`${PATH}?tab=files${query}`, REVIEWER);
  await waitFor(() => expect(document.querySelector('.file-browser__file')).not.toBeNull());
  return { ...page, api };
}

const codeText = () => document.querySelector('.file-browser .code-view__text')?.textContent;
const headText = () => document.querySelector('.file-browser__head')?.textContent;
/** 标出来的是第几行，没标是 undefined */
const markedLine = () => {
  const marker = document.querySelector<HTMLElement>('.file-browser .code-view__marker');
  return marker ? Number(marker.style.getPropertyValue('--line')) + 1 : undefined;
};
const errors = () =>
  [...document.querySelectorAll('.el-message--error')].map((item) => item.textContent?.trim());

const LINE_HEIGHT = 20;

/** jsdom 不排版：每行按 20px 算，藏着的（页签还没切过来）和浏览器里一样量出来是 0 */
function layOutLines(): void {
  function sizeOf(element: HTMLElement, size: number): number {
    return element.closest('[style*="display: none"]') ? 0 : size;
  }
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (
    this: HTMLElement,
  ) {
    return sizeOf(this, LINE_HEIGHT);
  });
  vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function (
    this: HTMLElement,
  ) {
    return sizeOf(this, Number(this.style.getPropertyValue('--line')) * LINE_HEIGHT);
  });
}

function clickTreeNode(label: string): void {
  const nodes = [...document.querySelectorAll<HTMLElement>('.el-tree-node__content')];
  nodes.find((node) => node.textContent?.trim() === label)?.click();
}

afterEach(() => vi.restoreAllMocks());

describe('先打开哪个文件', () => {
  it('技能包先看 skills/<技能名>/ 下面的 SKILL.md', async () => {
    await openFiles();
    await waitFor(() => expect(codeText()).toBe(`${GUIDE} 的内容`));
  });

  it('地址里指定的文件包里没有：说明一句，不换成别的，也不标行；目录照样能选', async () => {
    const { api, router } = await openFiles('&path=gone.py&line=1');
    expect(pageText()).toContain('包里没有这个文件');
    expect(headText()).toContain('gone.py');
    await flushPromises();
    expect(codeText()).toBeUndefined();
    expect(markedLine()).toBeUndefined();
    expect(api.sent(FILE)).toEqual([]);

    clickTreeNode('README.md');
    await waitFor(() => expect(codeText()).toBe('README.md 的内容'));
    expect(pageText()).not.toContain('包里没有这个文件');
    expect(markedLine()).toBeUndefined();
    expect(router.currentRoute.value.query).toEqual({ tab: 'files', path: 'README.md' });
  });
});

describe('太大的文件', () => {
  const asked = (api: ApiStub) => api.sent(FILE).map((call) => call.query.get('full'));

  it('先只给开头一段，点「显示全部」取全文', async () => {
    const { api } = await openFiles(`&path=${BIG}`);
    await waitFor(() => expect(codeText()).toBe(HEAD));
    expect(headText()).toContain('只显示开头一段');
    clickButton('显示全部');
    await waitFor(() => expect(codeText()).toBe(WHOLE));
    expect(headText()).not.toContain('只显示开头一段');
    expect(findButton('显示全部')).toBeUndefined();
    expect(asked(api)).toEqual([null, 'true']);
  });

  it('全文没取到：开头一段还在，弹一次提示，可以再点', async () => {
    const { api } = await openFiles(`&path=${BIG}`);
    await waitFor(() => expect(codeText()).toBe(HEAD));
    api.on(FILE, new Problem(500, 'STORE_INTERNAL_ERROR'));
    clickButton('显示全部');
    await waitFor(() => expect(errors()).toEqual(['服务器出错了']));
    expect(codeText()).toBe(HEAD);
    api.on(FILE, readFile);
    clickButton('显示全部');
    await waitFor(() => expect(codeText()).toBe(WHOLE));
    expect(errors()).toHaveLength(1);
  });

  it('全文回来以前换了别的文件：不能盖掉后来打开的', async () => {
    const { api } = await openFiles(`&path=${BIG}`);
    await waitFor(() => expect(codeText()).toBe(HEAD));
    let finish = (): void => undefined;
    const late = new Promise<void>((resolve) => (finish = resolve));
    api.on(FILE, (call) =>
      call.query.get('full') ? late.then(() => readFile(call)) : readFile(call),
    );
    clickButton('显示全部');
    clickTreeNode('README.md');
    await waitFor(() => expect(codeText()).toBe('README.md 的内容'));
    finish();
    await flushPromises();
    expect(codeText()).toBe('README.md 的内容');
  });

  it.each([
    ['没给的那一段里', 5],
    ['正好截断的那一行', 3],
  ])('要标的行在%s：自动取全文，再标出来', async (_, line) => {
    const { api } = await openFiles(`&path=${BIG}&line=${line}`);
    await waitFor(() => expect(codeText()).toBe(WHOLE));
    expect(markedLine()).toBe(line);
    expect(asked(api)).toEqual([null, 'true']);
  });

  it('要标的行就在开头一段里：不用取全文', async () => {
    const { api } = await openFiles(`&path=${BIG}&line=2`);
    await waitFor(() => expect(markedLine()).toBe(2));
    await flushPromises();
    expect(asked(api)).toEqual([null]);
  });

  it('已经打开着，再从检查报告点到没给的那一行：也自动取全文', async () => {
    await openFiles(`&path=${BIG}`);
    await waitFor(() => expect(codeText()).toBe(HEAD));
    document.querySelector<HTMLElement>('#tab-checks')?.click();
    await waitFor(() => expect(findButton(`${BIG}:5`)).toBeDefined());
    clickButton(`${BIG}:5`);
    await waitFor(() => expect(codeText()).toBe(WHOLE));
    expect(markedLine()).toBe(5);
  });

  it('全文已经在了，再从检查报告点过来：等页签切过来，滚到那一行', async () => {
    layOutLines();
    await openFiles(`&path=${BIG}`);
    await waitFor(() => expect(codeText()).toBe(HEAD));
    clickButton('显示全部');
    await waitFor(() => expect(codeText()).toBe(WHOLE));
    document.querySelector<HTMLElement>('#tab-checks')?.click();
    await waitFor(() => expect(findButton(`${BIG}:80`)).toBeDefined());
    clickButton(`${BIG}:80`);
    await waitFor(() => expect(markedLine()).toBe(80));
    const scroller = () => document.querySelector('.file-browser .code-view');
    // 上面留 5 行
    await waitFor(() => expect(scroller()?.scrollTop).toBe((79 - 5) * LINE_HEIGHT));
  });
});
