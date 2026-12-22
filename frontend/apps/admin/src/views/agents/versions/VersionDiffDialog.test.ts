import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getAgentVersion, getDraft } from '@/api/agents';
import { findByText, flush, mount, type MountOptions, unmountAll } from '@/testing';
import { fakeDraftEditor, provideFakeEditor, sampleGraph } from '@/testing/draftEditor';
import type { Graph } from '@/workflow/dsl/types';
import {
  agentOf,
  configOf,
  detailOf,
  draftOf,
  editGraph,
  problemOf,
  VIEWER,
  versionOf,
} from './fixtures';
import VersionDiffDialog from './VersionDiffDialog.vue';

vi.mock('@/api/agents', async (original) => ({
  ...(await original<typeof import('@/api/agents')>()),
  getAgentVersion: vi.fn(),
  getDraft: vi.fn(),
}));

const V2 = versionOf(2);
const PUBLISHED = sampleGraph('chat');

function promptedGraph(prompt: string): Graph {
  return editGraph(PUBLISHED, (graph) => {
    configOf(graph, 'agent').system_prompt = prompt;
  });
}

async function open(options: MountOptions) {
  const mounted = mount(
    VersionDiffDialog,
    { modelValue: true, agent: agentOf(VIEWER), version: V2 },
    {},
    options,
  );
  await flush();
  return mounted;
}

function dialog(): HTMLElement | null {
  return document.querySelector<HTMLElement>('.el-dialog');
}

function text(element: Element | null | undefined): string {
  return element?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
}

/** 字段行：[路径, 旧值, 新值] */
function fieldRows(): string[][] {
  return [...(dialog()?.querySelectorAll('.diff-fields__row') ?? [])].map((row) => [
    text(row.querySelector('.diff-fields__path')),
    text(row.querySelector('.diff-value--before .diff-value__text')),
    text(row.querySelector('.diff-value--after .diff-value__text')),
  ]);
}

describe('VersionDiffDialog', () => {
  beforeEach(() => {
    vi.mocked(getAgentVersion)
      .mockReset()
      .mockResolvedValue(detailOf(V2, 'simple', PUBLISHED));
    vi.mocked(getDraft).mockReset();
  });

  afterEach(unmountAll);

  it('compares the version with the draft in the editor, unsaved changes included', async () => {
    const editor = fakeDraftEditor({ graph: promptedGraph('还没保存') });
    await open({ provide: [provideFakeEditor(editor)] });

    expect(text(dialog()?.querySelector('.el-dialog__header'))).toBe('草稿相对 v2 的改动');
    expect(getAgentVersion).toHaveBeenCalledWith('a1', 'ver-2', expect.any(AbortSignal));
    expect(getDraft).not.toHaveBeenCalled();
    expect(fieldRows()).toEqual([['/config/system_prompt', '""', '还没保存']]);
  });

  it('says so when the draft is the same as the version', async () => {
    await open({ provide: [provideFakeEditor(fakeDraftEditor({ graph: PUBLISHED }))] });

    expect(text(dialog()?.querySelector('.empty-state'))).toBe('暂无改动');
  });

  it.each<[string, MountOptions]>([
    [
      'the editor has not loaded the draft yet',
      { provide: [provideFakeEditor(fakeDraftEditor({ graph: null }))] },
    ],
    ['there is no editor', {}],
  ])('fetches the draft when %s', async (_when, options) => {
    vi.mocked(getDraft).mockResolvedValue({
      ...draftOf(3),
      data: { ...draftOf(3).data, graph: promptedGraph('已保存') },
    });
    await open(options);

    expect(getDraft).toHaveBeenCalledWith('a1', expect.any(AbortSignal));
    expect(fieldRows()).toEqual([['/config/system_prompt', '""', '已保存']]);
  });

  it('offers a retry when the version cannot be loaded', async () => {
    vi.mocked(getAgentVersion).mockRejectedValueOnce(problemOf(404, 'AGENT_VERSION_NOT_FOUND'));
    await open({ provide: [provideFakeEditor(fakeDraftEditor({ graph: promptedGraph('新') }))] });

    expect(fieldRows()).toEqual([]);
    findByText('重试', 'button', dialog() ?? undefined)?.click();
    await vi.waitFor(() => expect(fieldRows()).toEqual([['/config/system_prompt', '""', '新']]));
    expect(getAgentVersion).toHaveBeenCalledTimes(2);
  });
});
