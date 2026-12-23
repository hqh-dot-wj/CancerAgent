import { afterEach, describe, expect, it, vi } from 'vitest';
import { i18n } from '@/plugins/i18n';
import { findByText, flush, mount, unmountAll } from '@/testing';
import { confirmationItem } from '../testing/pending';
import ConfirmationCard from './ConfirmationCard.vue';
import { scriptRequestOf } from './scriptRequest';

// 技能的脚本等确认（store-v1.md 10.4）：确认的人要看得到脚本拿到的全部内容

const t = i18n.global.t;
const LONG = `第一行\n${'长'.repeat(5000)}\n最后一行`;
/** 模型写的内容可能带标签：只能当文字显示 */
const MARKUP = '<b id="from-model">加粗</b>';
const SCRIPT = {
  tool_name: '作品发布',
  title: '发布草稿',
  operation: 'publish_draft',
  skill: 'douyin-publisher',
  description: '把工作区里的草稿发到创作者后台',
  side_effect: true,
};

function setup(args: Record<string, unknown>, tool: Record<string, unknown> = {}) {
  const onDecide = vi.fn();
  const item = confirmationItem('c1', { ...SCRIPT, arguments: args, ...tool });
  mount(ConfirmationCard, { item, closed: false, busy: false, locked: false, onDecide });
  return { card: document.querySelector<HTMLElement>('.confirmation-card')!, onDecide };
}

function blockOf(card: HTMLElement, label: string): HTMLElement | undefined {
  return [...card.querySelectorAll<HTMLElement>('.detail-block')].find(
    (block) => block.querySelector('.detail-block__label span')?.textContent === label,
  );
}

function argsIn(card: HTMLElement): (string | null)[] {
  return [...card.querySelectorAll('.argument-lines__item')].map((item) => item.textContent);
}

/** 要写入的文件：路径按钮、大小 */
function filesIn(card: HTMLElement): { path: string; size: string; toggle: HTMLElement }[] {
  return [...card.querySelectorAll('.script-request__file')].map((file) => {
    const toggle = file.querySelector<HTMLElement>('.detail-block__toggle')!;
    const label = file.querySelector('.detail-block__label')?.textContent ?? '';
    const path = toggle.textContent?.trim() ?? '';
    return { path, size: label.replace(path, '').trim(), toggle };
  });
}

describe('confirmation card of a skill script', () => {
  afterEach(() => {
    unmountAll();
  });

  it('names the tool and the script, with what the script does', () => {
    const { card, onDecide } = setup({ args: ['--all'] });
    expect(card.querySelector('.pending-card__title')?.textContent?.trim()).toBe(
      '作品发布 / publish_draft',
    );
    expect(card.querySelector('.confirmation-card__description')?.textContent?.trim()).toBe(
      SCRIPT.description,
    );
    expect(card.textContent).toContain(t('agentRuns.pending.sideEffect'));
    const approve = findByText(t('agentRuns.pending.approve'), 'button', card);
    expect(approve?.className).toContain('el-button--danger');
    approve?.click();
    expect(onDecide).toHaveBeenCalledWith(true);
  });

  it('marks characters that cannot be seen in arguments, file names and contents', async () => {
    const { card } = setup({
      args: ['--to=alice\u200b@example.test'],
      files: { 'inputs/report\u202efdp.sh': 'admin\u2066 # 只给管理员' },
    });
    expect(argsIn(card)).toEqual(['--to=alice\\u200b@example.test']);
    const [file] = filesIn(card);
    expect(file?.path).toBe('inputs/report\\u202efdp.sh');
    file?.toggle.click();
    await flush();
    expect(card.querySelector('.script-request__file pre')?.textContent).toBe(
      'admin\\u2066 # 只给管理员',
    );
    expect([...card.querySelectorAll('mark')].map((mark) => mark.textContent)).toEqual([
      '\\u200b',
      '\\u202e',
      '\\u2066',
    ]);
  });

  it('leaves out a description that is not there', () => {
    const { card } = setup({}, { description: '' });
    expect(card.querySelector('.confirmation-card__description')).toBeNull();
  });

  it('shows every argument on its own line, as it is', () => {
    const args = ['--title', '年终 总结', '', 'a\nb', MARKUP, LONG];
    const { card } = setup({ args });
    expect(argsIn(card)).toEqual(args);
    expect(document.getElementById('from-model')).toBeNull();
    expect(blockOf(card, t('agentRuns.scripts.filesToWrite'))).toBeUndefined();
  });

  it('lists the files to write, their full contents one click away', async () => {
    const files = { 'inputs/draft.md': LONG, 'inputs/a.html': MARKUP, 'inputs/empty.txt': '' };
    const { card } = setup({ files });
    expect(blockOf(card, t('agentRuns.scripts.args'))).toBeUndefined();
    expect(filesIn(card).map(({ path, size }) => [path, size])).toEqual([
      // 按 UTF-8 算：一个汉字 3 个字节
      ['inputs/draft.md', '15 KB'],
      ['inputs/a.html', '1 KB'],
      ['inputs/empty.txt', '0 KB'],
    ]);
    expect(card.querySelector('pre')).toBeNull();

    filesIn(card).forEach(({ toggle }) => toggle.click());
    await flush();
    expect([...card.querySelectorAll('pre')].map((item) => item.textContent)).toEqual([
      LONG,
      MARKUP,
      '',
    ]);
    expect(document.getElementById('from-model')).toBeNull();
  });

  it('says so when the script gets nothing', () => {
    for (const args of [{}, { args: [], files: {} }, { args: null, files: null }]) {
      const { card } = setup(args);
      expect(card.textContent).toContain(t('agentRuns.scripts.noArguments'));
      expect(card.querySelector('.detail-block')).toBeNull();
      unmountAll();
    }
  });

  it('shows the raw arguments when they are not what a script takes', () => {
    const wrong = { args: ['--all'], files: { 'a.md': 'x' }, env: { MODE: 'live' } };
    const { card } = setup(wrong);
    expect(card.querySelector('pre')?.textContent).toBe(JSON.stringify(wrong, null, 2));
    expect(scriptRequestOf({ args: 'x' })).toBeNull();
    expect(scriptRequestOf({ args: [1] })).toBeNull();
    expect(scriptRequestOf({ files: ['a.md'] })).toBeNull();
    expect(scriptRequestOf({ files: { 'a.md': 1 } })).toBeNull();
  });

  it('an ordinary tool with the same argument names keeps its JSON', () => {
    const args = { args: ['--all'], files: {} };
    const { card } = setup(args, { skill: null, description: '' });
    expect(card.querySelector('.pending-card__title span')?.textContent).toBe(
      '作品发布 / 发布草稿',
    );
    expect(card.querySelector('.confirmation-card__operation')?.textContent).toBe('publish_draft');
    expect(card.querySelector('pre')?.textContent).toBe(JSON.stringify(args, null, 2));
  });
});
