import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getAgentVersion, restoreDraft, type AgentVersionOut } from '@/api/agents';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { type FakeDraftEditor, fakeDraftEditor, provideFakeEditor } from '@/testing/draftEditor';
import {
  agentOf,
  detailOf,
  draftOf,
  EDITOR,
  OWNER,
  problemOf,
  VIEWER,
  versionOf,
} from './fixtures';
import VersionViewer from './VersionViewer.vue';

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  getAgentVersion: vi.fn(),
  restoreDraft: vi.fn(),
}));

// 简单表单是 FA2b 的：换成把收到的属性写在 data-* 上的替身
vi.mock('@/views/agents/build/SimpleForm.vue', async () => ({
  default: (await import('./SimpleFormStub')).default,
}));

const V2 = versionOf(2);

async function open(
  actions: string[] = OWNER,
  version: AgentVersionOut = V2,
  editor: FakeDraftEditor = fakeDraftEditor(),
) {
  const onRestored = vi.fn();
  const mounted = mount(
    VersionViewer,
    {
      modelValue: true,
      agent: agentOf(actions),
      version,
      onRestored,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    {},
    { provide: [provideFakeEditor(editor)] },
  );
  await flush();
  return { ...mounted, editor, onRestored };
}

function viewer(): HTMLElement {
  return document.querySelector('.el-dialog') as HTMLElement;
}

/** 标题栏：标题、标签、按钮各自的文字 */
function header(): string[] {
  const bar = viewer().querySelector('.el-dialog__header');
  return [...(bar?.querySelectorAll('h2, .el-tag, button:not(.el-dialog__headerbtn)') ?? [])].map(
    (element) => element.textContent?.trim() ?? '',
  );
}

function form(): HTMLElement | null {
  return viewer().querySelector('.simple-form-stub');
}

describe('VersionViewer', () => {
  beforeEach(() => {
    vi.mocked(getAgentVersion).mockReset().mockResolvedValue(detailOf(V2));
    vi.mocked(restoreDraft).mockReset().mockResolvedValue(draftOf(2));
  });

  afterEach(unmountAll);

  it('loads the version full screen and shows its graph as a read-only form without draft issues', async () => {
    await open();

    expect(getAgentVersion).toHaveBeenCalledWith('a1', 'ver-2', expect.any(AbortSignal));
    expect(viewer().classList).toContain('is-fullscreen');
    expect(header()).toEqual(['v2', '覆盖草稿']);
    expect(form()?.dataset).toMatchObject({
      kind: 'task',
      nodes: 'start,agent,end',
      disabled: 'true',
      issues: 'none',
    });
  });

  it('tags the current version', async () => {
    const current = versionOf(3, { is_current: true });
    vi.mocked(getAgentVersion).mockResolvedValue(detailOf(current));
    await open(VIEWER, current);

    expect(header()).toEqual(['v3', '当前']);
  });

  it('shows one line for a custom workflow until the read-only canvas arrives', async () => {
    vi.mocked(getAgentVersion).mockResolvedValue(detailOf(V2, 'custom'));
    await open();

    expect(form()).toBeNull();
    expect(viewer().querySelector('.empty-state')?.textContent?.trim()).toBe(
      '自定义流程暂不能查看',
    );
  });

  it.each<[string, string[], boolean]>([
    ['the owner', OWNER, true],
    ['an editor', EDITOR, true],
    ['a viewer', VIEWER, false],
  ])('offers %s to restore the draft only with edit', async (_who, actions, offered) => {
    await open(actions);

    expect(findByText('覆盖草稿', 'button', viewer()) !== undefined).toBe(offered);
  });

  it('restores the draft from the header, then closes', async () => {
    const editor = fakeDraftEditor();
    const reload = vi.spyOn(editor, 'reload');
    const { props, onRestored } = await open(OWNER, V2, editor);

    findByText('覆盖草稿', 'button', viewer())?.click();
    const box = await vi.waitFor(() => {
      const found = document.querySelector<HTMLElement>('.el-message-box');
      expect(found).not.toBeNull();
      return found as HTMLElement;
    });
    expect(box.textContent).toContain('当前草稿会被 v2 替换，未发布的修改会丢失');
    findByText('覆盖草稿', 'button', box)?.click();
    await vi.waitFor(() => expect(onRestored).toHaveBeenCalledTimes(1));

    expect(restoreDraft).toHaveBeenCalledWith('a1', 'ver-2', '"draft-1"');
    expect(reload).toHaveBeenCalledTimes(1);
    expect(props.modelValue).toBe(false);
  });

  it('offers a retry when the version cannot be loaded', async () => {
    vi.mocked(getAgentVersion).mockRejectedValueOnce(problemOf(404, 'AGENT_VERSION_NOT_FOUND'));
    await open();

    expect(form()).toBeNull();
    findByText('重试', 'button', viewer())?.click();
    await vi.waitFor(() => expect(form()).not.toBeNull());
    expect(getAgentVersion).toHaveBeenCalledTimes(2);
  });
});
