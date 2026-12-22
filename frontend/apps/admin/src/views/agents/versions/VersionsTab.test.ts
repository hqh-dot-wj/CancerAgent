import { formatDateTime } from '@agent-platform/shared';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  getAgentVersion,
  getDraft,
  listAgentVersions,
  restoreDraft,
  rollbackAgent,
} from '@/api/agents';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import {
  type FakeDraftEditor,
  fakeDraftEditor,
  provideFakeEditor,
  sampleDraftMeta,
  sampleGraph,
} from '@/testing/draftEditor';
import {
  agentOf,
  briefOf,
  configOf,
  detailOf,
  draftOf,
  editGraph,
  issueOf,
  OWNER,
  pageOf,
  problemOf,
  VIEWER,
  versionOf,
} from './fixtures';
import VersionsTab from './VersionsTab.vue';

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  listAgentVersions: vi.fn(),
  rollbackAgent: vi.fn(),
  restoreDraft: vi.fn(),
  getAgentVersion: vi.fn(),
  getDraft: vi.fn(),
}));

// 问题列表（FC1）、简单表单（FC2a）、画布（FC1）换成替身
vi.mock('@/workflow/editor/IssueList.vue', async () => ({
  default: (await import('./IssueListStub')).default,
}));
vi.mock('@/views/agents/build/SimpleForm.vue', async () => ({
  default: (await import('./SimpleFormStub')).default,
}));
vi.mock('@/workflow/canvas/WorkflowCanvas.vue', async () => ({
  default: (await import('./WorkflowCanvasStub')).default,
}));

const V3 = versionOf(3, { is_current: true, note: '换了模型' });
const V2 = versionOf(2, { note: '接上知识库' });
const V1 = versionOf(1, { published_by: null });
const PUBLISHER_ONLY = ['view', 'publish'];

async function setup(actions: string[] = OWNER, editor: FakeDraftEditor = fakeDraftEditor()) {
  const onChanged = vi.fn();
  const agent = agentOf(actions, { current_version: briefOf(V3) });
  const mounted = mount(
    VersionsTab,
    { agent, onChanged },
    {},
    { provide: [provideFakeEditor(editor)] },
  );
  await flush();
  return { ...mounted, editor, onChanged };
}

function text(element: Element | null | undefined): string {
  return element?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
}

function rows(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('.el-table__row')];
}

function cellsOf(row: HTMLElement | undefined): string[] {
  return [...(row?.querySelectorAll('td') ?? [])].map(text);
}

function actionsOf(row: HTMLElement | undefined): string[] {
  return [...(row?.querySelectorAll('.version-table__actions button') ?? [])].map(text);
}

function toasts(): string {
  return [...document.querySelectorAll('.el-message')].map(text).join('|');
}

/** 点按钮，等出现写着 message 的确认框，再点框里的 confirm */
async function confirm(trigger: HTMLElement | undefined, message: string, button: string) {
  trigger?.click();
  const box = await vi.waitFor(() => {
    const found = [...document.querySelectorAll<HTMLElement>('.el-message-box')].find((el) =>
      text(el.querySelector('.el-message-box__message')).includes(message),
    );
    expect(found).toBeDefined();
    return found as HTMLElement;
  });
  findByText(button, 'button', box)?.click();
  await flush();
}

function dialogTitled(title: string): HTMLElement | undefined {
  return [...document.querySelectorAll<HTMLElement>('.el-dialog')].find(
    (dialog) => text(dialog.querySelector('.el-dialog__header')) === title,
  );
}

describe('AgentVersionsTab', () => {
  beforeEach(() => {
    vi.mocked(listAgentVersions)
      .mockReset()
      .mockResolvedValue(pageOf([V3, V2, V1]));
    vi.mocked(rollbackAgent).mockReset().mockResolvedValue(agentOf(OWNER));
    vi.mocked(restoreDraft).mockReset().mockResolvedValue(draftOf(2));
    vi.mocked(getAgentVersion).mockReset().mockResolvedValue(detailOf(V2));
  });

  afterEach(unmountAll);

  it('lists the versions with the current one tagged, and every column survives an empty row', async () => {
    const { root } = await setup();

    expect(listAgentVersions).toHaveBeenCalledWith('a1', undefined);
    const headers = [...root.querySelectorAll('.el-table__header th')].map(text);
    expect(headers).toEqual(['版本', '说明', '发布人', '发布时间', '操作']);
    const [current, previous, first] = rows(root);
    const at = formatDateTime(V3.published_at);
    expect(cellsOf(current).slice(0, 4)).toEqual(['v3 当前', '换了模型', '爱丽丝', at]);
    expect(text(current?.querySelector('.el-tag--success'))).toBe('当前');
    expect(previous?.querySelector('.el-tag')).toBeNull();
    expect(cellsOf(first).slice(0, 3)).toEqual(['v1', '—', '—']);
    expect(text(root)).toContain('共 3 条');
    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBe(5);
  });

  it('says so in one line when nothing has been published', async () => {
    vi.mocked(listAgentVersions).mockResolvedValue(pageOf([]));
    const { root } = await setup();

    expect(text(root.querySelector('.empty-state'))).toBe('暂无版本');
  });

  it.each<[string, string[], string[], string[]]>([
    ['the owner', OWNER, ['查看', '对比', '覆盖草稿'], ['查看', '对比', '回滚', '覆盖草稿']],
    ['a publisher without edit', PUBLISHER_ONLY, ['查看', '对比'], ['查看', '对比', '回滚']],
    ['a viewer', VIEWER, ['查看', '对比'], ['查看', '对比']],
  ])('shows %s the row actions their rights allow', async (_who, actions, current, older) => {
    const { root } = await setup(actions);
    const [currentRow, olderRow] = rows(root);

    expect(actionsOf(currentRow)).toEqual(current);
    expect(actionsOf(olderRow)).toEqual(older);
  });

  it('rolls back after confirming, reloads the list, then tells the detail page', async () => {
    const moved = [{ ...V3, is_current: false }, { ...V2, is_current: true }, V1];
    vi.mocked(listAgentVersions)
      .mockResolvedValueOnce(pageOf([V3, V2, V1]))
      .mockResolvedValueOnce(pageOf(moved));
    const { root, onChanged } = await setup();

    await confirm(findByText('回滚', 'button', rows(root)[1]), '线上立即改用 v2，草稿不变', '回滚');
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));

    expect(rollbackAgent).toHaveBeenCalledWith('a1', 'ver-2');
    expect(listAgentVersions).toHaveBeenCalledTimes(2);
    expect(actionsOf(rows(root)[0])).toEqual(['查看', '对比', '回滚', '覆盖草稿']);
    expect(actionsOf(rows(root)[1])).toEqual(['查看', '对比', '覆盖草稿']);
    expect(toasts()).toContain('已回滚到 v2');
  });

  it('lists the issues of a refused rollback against that version, and can restore it into the draft', async () => {
    const missing = issueOf('KB_NOT_FOUND');
    vi.mocked(rollbackAgent).mockRejectedValue(
      problemOf(400, 'GRAPH_INVALID', { issues: [missing] }),
    );
    const editor = fakeDraftEditor();
    const reload = vi.spyOn(editor, 'reload');
    const { root, onChanged } = await setup(OWNER, editor);

    await confirm(findByText('回滚', 'button', rows(root)[1]), '线上立即改用 v2，草稿不变', '回滚');
    const dialog = await vi.waitFor(() => {
      const found = dialogTitled('不能回滚到 v2');
      expect(found).toBeDefined();
      return found as HTMLElement;
    });

    expect([...dialog.querySelectorAll('.issue-stub')].map(text)).toEqual(['KB_NOT_FOUND']);
    await vi.waitFor(() =>
      expect(dialog.querySelector('.issue-list-stub')?.getAttribute('data-graph')).toBe('task'),
    );
    expect(getAgentVersion).toHaveBeenCalledWith('a1', 'ver-2', expect.any(AbortSignal));
    expect(onChanged).not.toHaveBeenCalled();

    const message = '当前草稿会被 v2 替换，未发布的修改会丢失';
    await confirm(findByText('覆盖草稿', 'button', dialog), message, '覆盖草稿');
    await vi.waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
    expect(restoreDraft).toHaveBeenCalledWith('a1', 'ver-2', '"draft-1"');
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it('leaves restoring out of the refusal dialog without edit', async () => {
    vi.mocked(rollbackAgent).mockRejectedValue(
      problemOf(400, 'GRAPH_INVALID', { issues: [issueOf('MODEL_NOT_USABLE')] }),
    );
    const { root } = await setup(PUBLISHER_ONLY);

    await confirm(findByText('回滚', 'button', rows(root)[1]), '线上立即改用 v2，草稿不变', '回滚');
    const dialog = await vi.waitFor(() => {
      const found = dialogTitled('不能回滚到 v2');
      expect(found).toBeDefined();
      return found as HTMLElement;
    });

    expect([...dialog.querySelectorAll('.el-dialog__footer button')].map(text)).toEqual(['关闭']);
  });

  it('restores a version into the draft: saves first, sends the draft If-Match, then reloads', async () => {
    const editor = fakeDraftEditor({ meta: sampleDraftMeta({ etag: '"draft-5"' }) });
    const order: string[] = [];
    vi.spyOn(editor, 'flush').mockImplementation(async () => {
      order.push('flush');
      return true;
    });
    vi.mocked(restoreDraft).mockImplementation(async () => {
      order.push('restore');
      return draftOf(6);
    });
    vi.spyOn(editor, 'reload').mockImplementation(async () => {
      order.push('reload');
    });
    const { root, onChanged } = await setup(OWNER, editor);

    const message = '当前草稿会被 v2 替换，未发布的修改会丢失';
    await confirm(findByText('覆盖草稿', 'button', rows(root)[1]), message, '覆盖草稿');
    await vi.waitFor(() => expect(order).toEqual(['flush', 'restore', 'reload']));

    expect(restoreDraft).toHaveBeenCalledWith('a1', 'ver-2', '"draft-5"');
    expect(onChanged).toHaveBeenCalledTimes(1);
    expect(toasts()).toContain('已用 v2 覆盖草稿');
  });

  it('hands a 412 on restore over to the conflict dialog', async () => {
    vi.mocked(restoreDraft).mockRejectedValue(problemOf(412, 'ETAG_MISMATCH'));
    const editor = fakeDraftEditor();
    const reportConflict = vi.spyOn(editor, 'reportConflict');
    const reload = vi.spyOn(editor, 'reload');
    const { root, onChanged } = await setup(OWNER, editor);

    const message = '当前草稿会被 v2 替换，未发布的修改会丢失';
    await confirm(findByText('覆盖草稿', 'button', rows(root)[1]), message, '覆盖草稿');
    await vi.waitFor(() => expect(reportConflict).toHaveBeenCalledTimes(1));

    expect(reload).not.toHaveBeenCalled();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it('opens a version read-only and passes a restore from there on to the detail page', async () => {
    const { root, onChanged } = await setup();

    findByText('查看', 'button', rows(root)[1])?.click();
    const viewer = await vi.waitFor(() => {
      const found = document.querySelector<HTMLElement>('.el-dialog.is-fullscreen');
      expect(found?.querySelector('.simple-form-stub')).toBeTruthy();
      return found as HTMLElement;
    });
    expect(getAgentVersion).toHaveBeenCalledWith('a1', 'ver-2', expect.any(AbortSignal));

    const message = '当前草稿会被 v2 替换，未发布的修改会丢失';
    await confirm(findByText('覆盖草稿', 'button', viewer), message, '覆盖草稿');
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
  });

  it('compares a row with the draft in the editor', async () => {
    vi.mocked(getAgentVersion).mockResolvedValue(detailOf(V2, 'simple', sampleGraph('chat')));
    const draft = editGraph(sampleGraph('chat'), (graph) => {
      configOf(graph, 'agent').system_prompt = '新的提示词';
    });
    const { root } = await setup(VIEWER, fakeDraftEditor({ graph: draft }));

    findByText('对比', 'button', rows(root)[1])?.click();
    const dialog = await vi.waitFor(() => {
      const found = dialogTitled('草稿相对 v2 的改动');
      expect(found?.querySelector('.diff-fields__path')).toBeTruthy();
      return found as HTMLElement;
    });

    expect(getAgentVersion).toHaveBeenCalledWith('a1', 'ver-2', expect.any(AbortSignal));
    expect(getDraft).not.toHaveBeenCalled();
    expect(text(dialog.querySelector('.diff-fields__path'))).toBe('/config/system_prompt');
    expect(document.querySelector('.el-dialog.is-fullscreen')).toBeNull();
  });

  it('compares from the version viewer and goes back to it when the comparison closes', async () => {
    const { root } = await setup(VIEWER);

    findByText('查看', 'button', rows(root)[1])?.click();
    const viewer = await vi.waitFor(() => {
      const found = document.querySelector<HTMLElement>('.el-dialog.is-fullscreen');
      expect(found?.querySelector('.simple-form-stub')).toBeTruthy();
      return found as HTMLElement;
    });
    findByText('对比', 'button', viewer.querySelector('.el-dialog__header') ?? undefined)?.click();
    const dialog = await vi.waitFor(() => {
      const found = dialogTitled('草稿相对 v2 的改动');
      expect(found?.querySelector('.version-diff')).toBeTruthy();
      return found as HTMLElement;
    });

    dialog.querySelector<HTMLElement>('.el-dialog__headerbtn')?.click();
    await vi.waitFor(() => expect(dialogTitled('草稿相对 v2 的改动')).toBeUndefined());
    expect(document.querySelector('.el-dialog.is-fullscreen .simple-form-stub')).toBeTruthy();
  });

  it('reloads when the detail page brings a current version this page has not marked yet', async () => {
    const { props } = await setup();

    props.agent = agentOf(OWNER, { current_version: briefOf(V3), name: '改了名' });
    await flush();
    expect(listAgentVersions).toHaveBeenCalledTimes(1);

    props.agent = agentOf(OWNER, { current_version: briefOf(versionOf(4)) });
    await flush();
    expect(listAgentVersions).toHaveBeenCalledTimes(2);
  });
});
