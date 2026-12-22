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

// 简单表单是 FC2a 的、画布是 FC1 的：换成把收到的属性写在 data-* 上的替身
vi.mock('@/views/agents/build/SimpleForm.vue', async () => ({
  default: (await import('./SimpleFormStub')).default,
}));
vi.mock('@/workflow/canvas/WorkflowCanvas.vue', async () => ({
  default: (await import('./WorkflowCanvasStub')).default,
}));

const V2 = versionOf(2);

async function open(
  actions: string[] = OWNER,
  version: AgentVersionOut = V2,
  editor: FakeDraftEditor = fakeDraftEditor(),
) {
  const onRestored = vi.fn();
  const onCompare = vi.fn();
  const mounted = mount(
    VersionViewer,
    {
      modelValue: true,
      agent: agentOf(actions),
      version,
      onRestored,
      onCompare,
      'onUpdate:modelValue': (value: boolean) => {
        mounted.props.modelValue = value;
      },
    },
    {},
    { provide: [provideFakeEditor(editor)] },
  );
  await flush();
  return { ...mounted, editor, onRestored, onCompare };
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

function canvas(): HTMLElement | null {
  return viewer().querySelector('.workflow-canvas-stub');
}

/** 「表单 / 画布」切换的各项；没有切换时为空 */
function modes(): string[] {
  return [...viewer().querySelectorAll('.el-radio-button')].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

async function chooseMode(label: string): Promise<void> {
  const item = [...viewer().querySelectorAll('.el-radio-button')].find(
    (element) => element.textContent?.trim() === label,
  );
  item?.querySelector('input')?.click();
  await flush();
}

describe('VersionViewer', () => {
  beforeEach(() => {
    vi.mocked(getAgentVersion).mockReset().mockResolvedValue(detailOf(V2));
    vi.mocked(restoreDraft).mockReset().mockResolvedValue(draftOf(2));
  });

  afterEach(unmountAll);

  it('loads a simple version full screen as a read-only form without draft issues', async () => {
    await open();

    expect(getAgentVersion).toHaveBeenCalledWith('a1', 'ver-2', expect.any(AbortSignal));
    expect(viewer().classList).toContain('is-fullscreen');
    expect(header()).toEqual(['v2', '对比', '覆盖草稿']);
    expect(modes()).toEqual(['表单', '画布']);
    expect(form()?.dataset).toMatchObject({
      kind: 'task',
      nodes: 'start,agent,end',
      disabled: 'true',
      issues: 'none',
    });
    expect(canvas()).toBeNull();
  });

  it('switches a simple version to the read-only canvas, passing only the graph and readonly', async () => {
    await open();

    await chooseMode('画布');
    expect(form()).toBeNull();
    expect(canvas()?.dataset).toMatchObject({
      kind: 'task',
      nodes: 'start,agent,end',
      readonly: 'true',
      issues: 'none',
      limitBounds: 'none',
      runSlot: 'false',
    });

    await chooseMode('表单');
    expect(canvas()).toBeNull();
    expect(form()).not.toBeNull();
  });

  it('shows a custom version on the canvas only, without the switch', async () => {
    vi.mocked(getAgentVersion).mockResolvedValue(detailOf(V2, 'custom'));
    await open();

    expect(modes()).toEqual([]);
    expect(form()).toBeNull();
    expect(canvas()?.dataset).toMatchObject({ nodes: 'start,agent,end', readonly: 'true' });
  });

  it('starts on the form again when reopened', async () => {
    const { props } = await open();
    await chooseMode('画布');

    props.modelValue = false;
    await flush();
    props.modelValue = true;
    await vi.waitFor(() => expect(form()).not.toBeNull());
    expect(canvas()).toBeNull();
  });

  it('tags the current version', async () => {
    const current = versionOf(3, { is_current: true });
    vi.mocked(getAgentVersion).mockResolvedValue(detailOf(current));
    await open(VIEWER, current);

    expect(header()).toEqual(['v3', '当前', '对比']);
  });

  it.each<[string, string[], boolean]>([
    ['the owner', OWNER, true],
    ['an editor', EDITOR, true],
    ['a viewer', VIEWER, false],
  ])(
    'offers %s a comparison, and restoring the draft only with edit',
    async (_who, actions, edit) => {
      const { onCompare } = await open(actions);

      findByText('对比', 'button', viewer())?.click();
      expect(onCompare).toHaveBeenCalledTimes(1);
      expect(findByText('覆盖草稿', 'button', viewer()) !== undefined).toBe(edit);
    },
  );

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
    expect(canvas()).toBeNull();
    findByText('重试', 'button', viewer())?.click();
    await vi.waitFor(() => expect(form()).not.toBeNull());
    expect(getAgentVersion).toHaveBeenCalledTimes(2);
  });
});
