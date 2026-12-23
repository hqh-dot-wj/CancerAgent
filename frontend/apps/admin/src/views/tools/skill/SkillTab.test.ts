import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getSkillFile, getToolSkill } from '@/api/packages';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { drawer, messageTexts } from '../../models/shared/fixtures';
import { toolProblem } from '../fixtures';
import { skillContent, skillTool } from '../package/packageFixtures';
import SkillTab from './SkillTab.vue';

vi.mock('@/api/packages', async (original) => ({
  ...(await original<typeof import('@/api/packages')>()),
  getToolSkill: vi.fn(),
  getSkillFile: vi.fn(),
}));

async function open() {
  const mounted = mount(SkillTab, { tool: skillTool('t2') }, { permissions: ['tool.read'] });
  await flush();
  return mounted;
}

function fileNamed(root: HTMLElement, name: string): HTMLElement | undefined {
  return [...root.querySelectorAll<HTMLElement>('.el-tree-node__content')].find(
    (node) => node.querySelector('.skill-tab__file')?.textContent === name,
  );
}

describe('SkillTab', () => {
  beforeEach(() => {
    vi.mocked(getToolSkill).mockReset().mockResolvedValue(skillContent());
    vi.mocked(getSkillFile).mockReset().mockResolvedValue({
      path: 'scripts/publish.py',
      size: 2048,
      is_text: true,
      text: 'print("<b>x</b>")',
      truncated: true,
    });
  });

  afterEach(unmountAll);

  it('shows the instructions as plain text, not as Markdown or HTML', async () => {
    const { root } = await open();
    const body = root.querySelector('.skill-tab__body');
    expect(body?.textContent).toBe('# 发布\n\n先检查 <video> 再发布。');
    expect(body?.children).toHaveLength(0);
    const facts = root.querySelector('.skill-tab__facts')?.textContent;
    expect(facts).toBe('许可证MITowner内容组');
  });

  it('opens a text file as plain text and marks it when it was cut', async () => {
    const { root } = await open();
    fileNamed(root, 'publish.py')?.click();
    await flush();
    await flush();
    expect(getSkillFile).toHaveBeenCalledWith('t2', 'scripts/publish.py', expect.any(AbortSignal));
    expect(drawer().querySelector('.skill-file__path')?.textContent).toBe('scripts/publish.py');
    expect(drawer().querySelector('.skill-file__text')?.textContent).toBe('print("<b>x</b>")');
    expect(drawer().querySelector('.skill-file__text b')).toBeNull();
    expect(drawer().textContent).toContain('已截断');
  });

  it.each([
    ['Enter', 'Enter'],
    ['Space', ' '],
  ])('opens the focused file with %s, like a click', async (code, key) => {
    const { root } = await open();
    const press = (name: string) => {
      const item = fileNamed(root, name)?.closest<HTMLElement>('[role="treeitem"]');
      item?.focus();
      const event = new KeyboardEvent('keydown', { code, key, bubbles: true, cancelable: true });
      item?.dispatchEvent(event);
      return { item, event };
    };
    const folder = press('scripts').item;
    press('cover.png');
    await flush();
    expect(folder?.classList).not.toContain('is-expanded');
    expect(getSkillFile).not.toHaveBeenCalled();

    const { event } = press('SKILL.md');
    // 空格不能让页面往下滚
    expect(event.defaultPrevented).toBe(true);
    await vi.waitFor(() =>
      expect(getSkillFile).toHaveBeenCalledWith('t2', 'SKILL.md', expect.any(AbortSignal)),
    );
  });

  it('does not open binary files or folders', async () => {
    const { root } = await open();
    expect(fileNamed(root, 'cover.png')?.textContent).toContain('二进制');
    fileNamed(root, 'cover.png')?.click();
    fileNamed(root, 'scripts')?.click();
    await flush();
    expect(getSkillFile).not.toHaveBeenCalled();
  });

  it('says why a file cannot be read and retries', async () => {
    vi.mocked(getSkillFile).mockRejectedValueOnce(toolProblem('PACKAGE_ARCHIVE_UNAVAILABLE', 503));
    const { root } = await open();
    fileNamed(root, 'SKILL.md')?.click();
    await vi.waitFor(() => expect(drawer().textContent).toContain('读不到已安装的包'));
    findByText('重试', 'button', drawer())?.click();
    await vi.waitFor(() =>
      expect(drawer().querySelector('.skill-file__text')?.textContent).toContain('print'),
    );
  });

  it('follows the current version', async () => {
    const { root, props } = await open();
    vi.mocked(getToolSkill).mockResolvedValue(skillContent({ body: '新说明', files: [] }));
    props.tool = skillTool('t2', { etag: 'W/"2"' });
    await vi.waitFor(() =>
      expect(root.querySelector('.skill-tab__body')?.textContent).toBe('新说明'),
    );
    expect(root.textContent).toContain('暂无文件');
  });

  it('keeps the old instructions and says why the new ones could not be read', async () => {
    const { root, props } = await open();
    vi.mocked(getToolSkill).mockRejectedValue(toolProblem('PACKAGE_ARCHIVE_UNAVAILABLE', 503));
    props.tool = skillTool('t2', { etag: 'W/"2"' });
    await vi.waitFor(() => expect(messageTexts()).toEqual(['读不到已安装的包']));
    expect(root.querySelector('.skill-tab__body')?.textContent).toContain('# 发布');
  });
});
