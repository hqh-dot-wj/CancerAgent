import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  activateFunctionVersion,
  getFunctionVersion,
  listFunctionVersions,
} from '@/api/toolFunctions';
import { resetUserNames } from '@/composables/useUserNames';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { acceptConfirm, dialog, messageTexts } from '../../models/shared/fixtures';
import { page, toolProblem } from '../fixtures';
import { editorIn, functionTool, functionVersion, SOURCE, versionItem } from './functionFixtures';
import VersionsTab from './VersionsTab.vue';

vi.mock('@/api/toolFunctions', async (original) => ({
  ...(await original<typeof import('@/api/toolFunctions')>()),
  listFunctionVersions: vi.fn(),
  getFunctionVersion: vi.fn(),
  activateFunctionVersion: vi.fn(),
}));

vi.mock('@/api/directory', async (original) => ({
  ...(await original<typeof import('@/api/directory')>()),
  resolveUserNames: async (ids: string[]) =>
    ids.map((id) => ({ id, display_name: `用户 ${id}`, username: id, status: 'active' })),
}));

const READER = { permissions: ['tool.read'] };
const MANAGER = { permissions: ['tool.read', 'tool.manage'] };

function open(viewer = MANAGER, extra: Parameters<typeof functionTool>[1] = {}) {
  const onChanged = vi.fn();
  const mounted = mount(VersionsTab, { tool: functionTool('fn1', extra), onChanged }, viewer);
  return { ...mounted, onChanged };
}

function rows(root: HTMLElement): string[][] {
  return [...root.querySelectorAll('.el-table__body tr')].map((row) =>
    [...row.querySelectorAll('td')].map((cell) => cell.textContent?.trim() ?? ''),
  );
}

function headers(root: HTMLElement): string[] {
  return [...root.querySelectorAll('.el-table__header th')].map(
    (cell) => cell.textContent?.trim() ?? '',
  );
}

function rowOf(root: HTMLElement, version: string): HTMLElement | undefined {
  return [...root.querySelectorAll<HTMLElement>('.el-table__body tr')].find((row) =>
    row.textContent?.includes(version),
  );
}

describe('VersionsTab', () => {
  beforeEach(() => {
    resetUserNames();
    vi.mocked(listFunctionVersions)
      .mockReset()
      .mockResolvedValue(
        page([
          versionItem(2, { current: true, note: '修了大小写', created_by: 'u-a' }),
          versionItem(1, { created_by: 'u-b' }),
        ]),
      );
    vi.mocked(getFunctionVersion).mockReset().mockResolvedValue(functionVersion(1));
    vi.mocked(activateFunctionVersion).mockReset();
  });

  afterEach(unmountAll);

  it('lists the versions, newest first, with who published them', async () => {
    const { root } = open();
    await vi.waitFor(() => expect(rows(root)).toHaveLength(2));
    expect(listFunctionVersions).toHaveBeenCalledWith('fn1', { cursor: undefined });
    expect(headers(root)).toEqual(['版本号', '说明', '发布人', '发布时间', '操作']);
    await vi.waitFor(() => expect(rows(root)[0]?.[2]).toBe('用户 u-a'));
    expect(rows(root)[0]?.slice(0, 2)).toEqual(['v2 当前', '修了大小写']);
    expect(rows(root)[1]?.[1]).toBe('—');
    expect(rows(root)[0]?.[4]).toBe('查看代码');
    expect(rows(root)[1]?.[4]).toBe('查看代码设为当前');
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('only lists the versions for tool.read', async () => {
    const { root } = open(READER);
    await vi.waitFor(() => expect(rows(root)).toHaveLength(2));
    expect(headers(root)).toEqual(['版本号', '说明', '发布人', '发布时间']);
  });

  it('makes an old version current after the confirmation', async () => {
    vi.mocked(activateFunctionVersion).mockResolvedValue(functionTool('fn1'));
    const { root, onChanged } = open();
    await vi.waitFor(() => expect(rowOf(root, 'v1')).toBeDefined());
    findByText('设为当前', 'button', rowOf(root, 'v1'))?.click();

    expect(await acceptConfirm()).toBe('所有绑定马上改用 v1');
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(activateFunctionVersion).toHaveBeenCalledWith('fn1', 'fnv_1');
    expect(messageTexts()).toContain('已设为当前版本');
  });

  it('says why a version could not be made current', async () => {
    vi.mocked(activateFunctionVersion).mockRejectedValue(
      toolProblem('FUNCTION_VERSION_NOT_FOUND', 404),
    );
    const { root, onChanged } = open();
    await vi.waitFor(() => expect(rowOf(root, 'v1')).toBeDefined());
    findByText('设为当前', 'button', rowOf(root, 'v1'))?.click();
    await acceptConfirm();
    await vi.waitFor(() => expect(messageTexts()).toContain('版本不存在'));
    expect(onChanged).not.toHaveBeenCalled();
  });

  it('shows the code of a version, read-only', async () => {
    const { root } = open();
    await vi.waitFor(() => expect(rowOf(root, 'v1')).toBeDefined());
    findByText('查看代码', 'button', rowOf(root, 'v1'))?.click();

    await vi.waitFor(() => expect(editorIn(dialog())).not.toBeNull());
    expect(getFunctionVersion).toHaveBeenCalledWith('fn1', 'fnv_1', expect.any(AbortSignal));
    expect(dialog().querySelector('.el-dialog__title')?.textContent).toBe('v1');
    const view = editorIn(dialog());
    expect(view?.state.doc.toString()).toBe(SOURCE);
    expect(view?.state.readOnly).toBe(true);
  });

  it('reloads when the current version changes', async () => {
    const { props } = open();
    await flush();
    expect(listFunctionVersions).toHaveBeenCalledTimes(1);
    props.tool = functionTool('fn1', {
      function: { ...functionTool('fn1').function!, current_version_id: 'fnv_1' },
    });
    await vi.waitFor(() => expect(listFunctionVersions).toHaveBeenCalledTimes(2));
  });

  it('hides “make current” on revoked tools', async () => {
    const { root } = open(MANAGER, { status: 'revoked' });
    await vi.waitFor(() => expect(rows(root)).toHaveLength(2));
    expect(findByText('设为当前', 'button', root)).toBeUndefined();
  });
});
