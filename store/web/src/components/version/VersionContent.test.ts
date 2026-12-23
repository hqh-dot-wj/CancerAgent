import { flushPromises } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import type { FileDiff, FileEntry, VersionDetail } from '@/api/types';
import {
  type ApiCall,
  type ApiStub,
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
/** 包里带标记、链接、图片和看不见的字符，都只能当文字显示 */
const MARKUP = '<b>加粗</b> ![图](https://img.example.test/a.png) [链接](https://example.test/)';
const FILES: FileEntry[] = [
  { path: 'SKILL.md', size: 120, is_text: true },
  { path: 'assets/cover.png', size: 2_048, is_text: false },
  { path: 'scripts/main.py', size: 64, is_text: true },
];
const TEXTS: Record<string, string> = {
  'SKILL.md': `# 说明\n${MARKUP}\n`,
  'scripts/main.py': 'import os\nname = "a\u202Eb"\nprint(name)\n',
};

function readFile({ query }: ApiCall) {
  const path = query.get('path') ?? '';
  const text = TEXTS[path];
  return text === undefined
    ? new Problem(404, 'FILE_NOT_FOUND')
    : { path, size: text.length, is_text: true, text, truncated: false };
}

async function openContent(
  query: string,
  overrides: Partial<VersionDetail> = {},
  replies: Parameters<typeof stubApi>[0] = {},
): Promise<Page & { api: ApiStub }> {
  const api = stubApi({
    [`GET ${PATH}`]: makeVersion(overrides),
    [`GET ${PATH}/changes`]: { base_version: null, permissions: [], files: [] },
    [`GET ${PATH}/files`]: FILES,
    [`GET ${PATH}/file`]: readFile,
    ...replies,
  });
  const page = await openPage(`${PATH}${query}`, REVIEWER);
  await waitFor(() => expect(document.querySelector('.version-content')).not.toBeNull());
  return { ...page, api };
}

const codeText = () => document.querySelector('.file-browser .code-view__text')?.textContent;

/** 页面上不能出现包里的标记生成的元素，也不能有指向包里网址的链接、图片 */
function expectNoMarkup(): void {
  const content = document.querySelector('.version-content');
  expect(content?.querySelector('b, img, iframe, script')).toBeNull();
  expect(content?.querySelector('a[href*="example.test"], [src*="example.test"]')).toBeNull();
}

function clickTreeNode(label: string): void {
  const nodes = [...document.querySelectorAll<HTMLElement>('.el-tree-node__content')];
  nodes.find((node) => node.textContent?.trim() === label)?.click();
}

describe('文件', () => {
  it('先打开说明文件；里面的标记、图片、链接原样显示，不渲染', async () => {
    await openContent('?tab=files');
    await waitFor(() => expect(codeText()).toBe(TEXTS['SKILL.md']));
    expectNoMarkup();
  });

  it('点树里的文件就打开它，地址跟着变；看不见的字符标出来', async () => {
    const { router } = await openContent('?tab=files');
    await waitFor(() => expect(codeText()).toBeDefined());
    clickTreeNode('main.py');
    await waitFor(() => expect(codeText()).toContain('name = "a[U+202E]b"'));
    expect(router.currentRoute.value.query).toMatchObject({
      tab: 'files',
      path: 'scripts/main.py',
    });
  });

  it('二进制文件不取内容，只说明', async () => {
    const { api } = await openContent('?tab=files&path=assets/cover.png');
    await waitFor(() => expect(pageText()).toContain('二进制文件，不显示内容'));
    expect(pageText()).toContain('2.0 KB');
    expect(api.sent(`GET ${PATH}/file`)).toEqual([]);
  });

  it('取一个文件失败时说明原因，目录还在，能换别的看', async () => {
    const { api } = await openContent(
      '?tab=files&path=scripts/main.py',
      {},
      {
        [`GET ${PATH}/file`]: new Problem(404, 'FILE_NOT_FOUND'),
      },
    );
    await waitFor(() => expect(pageText()).toContain('包里没有这个文件'));
    api.on(`GET ${PATH}/file`, readFile);
    clickTreeNode('SKILL.md');
    await waitFor(() => expect(codeText()).toBe(TEXTS['SKILL.md']));
  });

  it('文件太大只给了开头一段时要说明', async () => {
    await openContent(
      '?tab=files',
      {},
      {
        [`GET ${PATH}/file`]: {
          path: 'SKILL.md',
          size: 9,
          is_text: true,
          text: 'a',
          truncated: true,
        },
      },
    );
    await waitFor(() => expect(pageText()).toContain('文件太大，只显示开头一段'));
  });
});

describe('检查报告', () => {
  const findings = [
    { rule: 'external-link', level: 'info', file: 'SKILL.md', line: 2, message: '有外部链接' },
    { rule: 'dynamic-import', level: 'warning', file: 'scripts/main.py', line: 2, message: MARKUP },
    { rule: 'too-many-files', level: 'error', file: null, line: null, message: '文件太多' },
  ] as const;

  it('按检查器分组写中文名，没有名字的用原名；严重的在前，颜色不同', async () => {
    const checks = [
      makeCheck({ checker: 'code', result: 'failed', findings: [...findings] }),
      makeCheck({ checker: 'future_checker', result: 'passed' }),
    ];
    await openContent('?tab=checks', { checks });
    const groups = [...document.querySelectorAll('.check-reports__group')];
    expect(groups.map((group) => group.querySelector('h2')?.textContent)).toEqual([
      '代码',
      'future_checker',
    ]);
    const rows = [...(groups[0]?.querySelectorAll('tbody tr') ?? [])];
    expect(rows.map((row) => row.querySelector('.el-tag')?.textContent?.trim())).toEqual([
      '错误',
      '警告',
      '提示',
    ]);
    const tones = rows.map(
      (row) => row.querySelector('.el-tag')?.className.match(/el-tag--\w+/)?.[0],
    );
    expect(new Set(tones).size).toBe(3);
    expect(rows[1]?.textContent).toContain('<b>加粗</b>');
    expectNoMarkup();
  });

  it('点位置打开那个文件，标出那一行', async () => {
    const checks = [makeCheck({ checker: 'code', result: 'warning', findings: [findings[1]] })];
    const { router } = await openContent('?tab=checks', { checks });
    findButton('scripts/main.py:2')?.click();
    await waitFor(() => expect(codeText()).toContain('import os'));
    expect(router.currentRoute.value.query).toMatchObject({
      tab: 'files',
      path: 'scripts/main.py',
      line: '2',
    });
    const marker = document.querySelector<HTMLElement>('.file-browser .code-view__marker');
    expect(marker?.style.getPropertyValue('--line')).toBe('1');
  });
});

describe('差异', () => {
  const diff: FileDiff = {
    path: 'SKILL.md',
    base_version: '1.1.0',
    too_large: false,
    lines: [
      { kind: 'context', old_line: 4, new_line: 4, text: '没变的' },
      { kind: 'removed', old_line: 5, new_line: null, text: '旧的一行' },
      { kind: 'added', old_line: null, new_line: 5, text: `${MARKUP}\u200B` },
    ],
  };
  const changes = {
    base_version: '1.1.0',
    permissions: [],
    files: [
      { path: 'SKILL.md', change: 'modified', is_text: true, before_size: 100, after_size: 120 },
      {
        path: 'assets/cover.png',
        change: 'added',
        is_text: false,
        before_size: null,
        after_size: 9,
      },
      { path: 'old.py', change: 'removed', is_text: true, before_size: 9, after_size: null },
    ],
  };

  it('左边列出增删改的文件，右边逐行显示；内容只当文字', async () => {
    await openContent(
      '?tab=diff',
      {},
      {
        [`GET ${PATH}/changes`]: changes,
        [`GET ${PATH}/diff`]: diff,
      },
    );
    await waitFor(() => expect(document.querySelectorAll('.diff-view__line')).toHaveLength(3));
    const files = [...document.querySelectorAll('.file-diffs__item')].map(
      (item) => item.textContent,
    );
    expect(files).toEqual(['修改SKILL.md', '新增assets/cover.png', '删除old.py']);
    const lines = [...document.querySelectorAll('.diff-view__line')].map(
      (line) => line.textContent,
    );
    expect(lines[0]).toBe('44 没变的');
    expect(lines[1]).toBe('5-旧的一行');
    expect(lines[2]).toBe(`5+${MARKUP}[U+200B]`);
    expect(document.querySelectorAll('.diff-view__gap')).toHaveLength(1);
    expectNoMarkup();
  });

  it('二进制的不去比，太大的说明原因', async () => {
    const { api } = await openContent(
      '?tab=diff&path=assets/cover.png',
      {},
      {
        [`GET ${PATH}/changes`]: changes,
        [`GET ${PATH}/diff`]: { ...diff, path: 'old.py', lines: [], too_large: true },
      },
    );
    await waitFor(() => expect(pageText()).toContain('二进制文件，不能逐行比较'));
    expect(api.sent(`GET ${PATH}/diff`)).toEqual([]);
    [...document.querySelectorAll<HTMLElement>('.file-diffs__item')].at(-1)?.click();
    await waitFor(() => expect(pageText()).toContain('改动太多，没有逐行比较'));
  });

  it('没有更早的已发布版本时说明', async () => {
    await openContent('?tab=diff');
    await waitFor(() => expect(pageText()).toContain('没有更早的已发布版本'));
  });
});

describe('概览和审核记录', () => {
  it('清单里的主页地址不做成链接', async () => {
    const manifest = { summary: MARKUP, homepage: 'https://example.test/' };
    await openContent('', { manifest });
    await flushPromises();
    expect(document.querySelector('.manifest-panel')?.textContent).toContain(
      'https://example.test/',
    );
    expectNoMarkup();
  });

  it('以前那次上传的审核记录也在，标明不是这一次的', async () => {
    const review = {
      reviewer: { id: REVIEWER.id, display_name: '吴三' },
      checklist: [],
      created_at: '2026-12-21T09:12:00Z',
    };
    await openContent('?tab=reviews', {
      reviews: [
        { ...review, id: 'rev_2', version_id: 'ver_0002', decision: 'approve', comment: null },
        { ...review, id: 'rev_1', version_id: 'ver_0001', decision: 'reject', comment: '补上说明' },
      ],
    });
    const items = [...document.querySelectorAll('.review-history li')].map((li) => li.textContent);
    expect(items[0]).toContain('通过');
    expect(items[0]).not.toContain('以前的上传');
    expect(items[1]).toContain('驳回');
    expect(items[1]).toContain('以前的上传');
    expect(items[1]).toContain('补上说明');
  });
});
