import { flushPromises } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import type { Changes, DiffLine, FileChange, FileDiff } from '@/api/types';
import {
  type ApiStub,
  makeVersion,
  openPage,
  pageText,
  Problem,
  type Reply,
  REVIEWER,
  stubApi,
  waitFor,
} from '@/testing';

const PATH = '/packages/com.example/douyin-publisher/versions/1.2.0';
const CHANGES = `GET ${PATH}/changes`;
const DIFF = `GET ${PATH}/diff`;
const MIB = 1024 * 1024;

function line(kind: DiffLine['kind'], number: number, text: string): DiffLine {
  const old = kind === 'added' ? null : number;
  return { kind, old_line: old, new_line: kind === 'removed' ? null : number, text };
}

function makeChange(overrides: Partial<FileChange> = {}): FileChange {
  return {
    path: 'SKILL.md',
    change: 'modified',
    is_text: true,
    before_size: 100,
    after_size: 120,
    ...overrides,
  };
}

function changesFrom(base: string, files = [makeChange()]): Changes {
  return { base_version: base, permissions: [], files };
}

function makeDiff(overrides: Partial<FileDiff> = {}): FileDiff {
  return {
    path: 'SKILL.md',
    base_version: '1.1.0',
    too_large: false,
    lines: [line('removed', 1, '旧的'), line('added', 1, '新的')],
    ...overrides,
  };
}

async function openDiff(changes: Reply, diff: Reply, query = ''): Promise<ApiStub> {
  const api = stubApi({ [`GET ${PATH}`]: makeVersion(), [CHANGES]: changes, [DIFF]: diff });
  await openPage(`${PATH}?tab=diff${query}`, REVIEWER);
  await waitFor(() => expect(document.querySelector('.version-content__diff')).not.toBeNull());
  return api;
}

const headText = () => document.querySelector('.file-diffs__head')?.textContent;
const contentText = () => document.querySelector('.file-diffs__content')?.textContent?.trim();
const lineTexts = () =>
  [...document.querySelectorAll('.diff-view__line')].map((item) => item.textContent);
const fileNames = () =>
  [...document.querySelectorAll('.file-diffs__item')].map((item) => item.textContent);

describe('和哪个版本比', () => {
  it('写在文件旁边', async () => {
    await openDiff(changesFrom('1.1.0'), makeDiff());
    await waitFor(() => expect(lineTexts()).toHaveLength(2));
    expect(headText()).toContain('和 1.1.0 相比');
  });

  it('文件没有变化时也写明', async () => {
    await openDiff(changesFrom('1.0.0', []), makeDiff());
    await waitFor(() => expect(pageText()).toContain('和 1.0.0 相比，文件没有变化'));
  });

  it('中间又发布了一个版本，差异和列表对不上：重新取一次列表', async () => {
    let base = '1.1.0';
    const api = await openDiff(
      () => changesFrom(base),
      () => {
        base = '1.1.1';
        return makeDiff({ base_version: base });
      },
    );
    await waitFor(() => expect(headText()).toContain('和 1.1.1 相比'));
    await waitFor(() => expect(lineTexts()).toHaveLength(2));
    await flushPromises();
    expect(api.sent(CHANGES)).toHaveLength(2);
  });

  it('列表里的文件在新的基准版本里没有了（404）：也重新取列表，看第一个文件', async () => {
    const removed = makeChange({ path: 'old.py', change: 'removed', after_size: null });
    let changes = changesFrom('1.1.0', [makeChange(), removed]);
    const api = await openDiff(
      () => changes,
      ({ query }) => {
        changes = changesFrom('1.1.1');
        return query.get('path') === 'old.py'
          ? new Problem(404, 'FILE_NOT_FOUND')
          : makeDiff({ base_version: '1.1.1' });
      },
      '&path=old.py',
    );
    await waitFor(() => expect(lineTexts()).toHaveLength(2));
    expect(fileNames()).toEqual(['修改SKILL.md']);
    expect(headText()).toContain('和 1.1.1 相比');
    expect(api.sent(CHANGES)).toHaveLength(2);
  });

  it('重新取了还是对不上：不再反复取', async () => {
    const api = await openDiff(changesFrom('1.1.0'), makeDiff({ base_version: '1.1.1' }));
    await waitFor(() => expect(api.sent(CHANGES)).toHaveLength(2));
    await flushPromises();
    await flushPromises();
    expect(api.sent(CHANGES)).toHaveLength(2);
    expect(api.sent(DIFF)).toHaveLength(1);
  });

  it('两边对得上时只取一次', async () => {
    const api = await openDiff(changesFrom('1.1.0'), makeDiff());
    await waitFor(() => expect(lineTexts()).toHaveLength(2));
    await flushPromises();
    expect(api.sent(CHANGES)).toHaveLength(1);
    expect(api.sent(DIFF)).toHaveLength(1);
  });
});

describe('不逐行显示的', () => {
  const same = [line('removed', 1, 'a'), line('removed', 2, 'b')];
  const endings = [...same, line('added', 1, 'a'), line('added', 2, 'b')];
  const large = { before_size: MIB, after_size: MIB + 1 };

  it.each([
    [
      '新增的空文件',
      { change: 'added', before_size: null, after_size: 0 },
      { lines: [] },
      '空文件',
    ],
    [
      '删除的空文件',
      { change: 'removed', before_size: 0, after_size: null },
      { lines: [] },
      '空文件',
    ],
    ['只改了换行符', {}, { lines: endings }, '只改了换行符'],
    ['改动的行太多', {}, { lines: [], too_large: true }, '改动太多，没有逐行比较'],
    ['文件太大', large, { lines: [], too_large: true }, '文件太大，没有逐行比较'],
    [
      '正好 1 MiB 的不算太大',
      { before_size: null, after_size: MIB },
      { lines: [], too_large: true },
      '改动太多，没有逐行比较',
    ],
  ] as const)('%s', async (_, change, diff, expected) => {
    await openDiff(
      changesFrom('1.1.0', [makeChange(change)]),
      makeDiff({ ...diff, lines: [...diff.lines] }),
    );
    await waitFor(() => expect(contentText()).toBe(expected));
    expect(lineTexts()).toEqual([]);
  });

  it('同一行挪了位置，不能说成只改了换行符', async () => {
    const moved: DiffLine[] = [
      { kind: 'removed', old_line: 1, new_line: null, text: 'return' },
      { kind: 'context', old_line: 2, new_line: 1, text: 'check()' },
      { kind: 'added', old_line: null, new_line: 2, text: 'return' },
    ];
    await openDiff(changesFrom('1.1.0'), makeDiff({ lines: moved }));
    await waitFor(() => expect(lineTexts()).toEqual(['1-return', '21 check()', '2+return']));
    expect(pageText()).not.toContain('只改了换行符');
  });
});
