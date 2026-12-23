import { afterEach, describe, expect, it } from 'vitest';
import { i18n } from '@/plugins/i18n';
import { mount, unmountAll } from '@/testing';
import { permissionChange, permissionDiff, permissions } from './packageFixtures';
import PermissionChanges from './PermissionChanges.vue';
import { changeRows } from './permissionChanges';
import PermissionSummary from './PermissionSummary.vue';

const translate = (key: string, named?: Record<string, unknown>) => i18n.global.t(key, named ?? {});

function textOf(element: Element | null | undefined): string {
  return element?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
}

describe('permission changes', () => {
  afterEach(unmountAll);

  it('writes each kind of change with its unit or word', () => {
    const rows = changeRows(
      permissionDiff([
        permissionChange('risk', { before: 'L1', after: 'L2' }),
        permissionChange('subprocess', { before: false, after: true }),
        permissionChange('timeout', { before: 30, after: 60 }),
        permissionChange('memory', { before: 256, after: 128 }),
        permissionChange('action', { name: 'refund', before: false, after: true }),
        permissionChange('action', { name: 'cancel', change: 'added', after: true }),
      ]),
      translate,
    );
    expect(rows.map((row) => [row.name, row.before, row.after])).toEqual([
      ['', 'L1', 'L2'],
      ['', '不允许', '允许'],
      ['', '30 秒', '60 秒'],
      ['', '256 MB', '128 MB'],
      ['refund', '无副作用', '有副作用'],
      ['cancel', '', '有副作用'],
    ]);
  });

  it('puts what expands the permissions first and marks it red', () => {
    const { root } = mount(PermissionChanges, {
      diff: permissionDiff([
        permissionChange('runtime', { change: 'removed', name: 'httpx' }),
        permissionChange('network', {
          change: 'added',
          name: 'files.example.test',
          expanded: true,
        }),
        permissionChange('timeout', { before: 30, after: 60, expanded: true }),
      ]),
    });
    const rows = [...root.querySelectorAll('.permission-changes__row')];
    expect(rows.map((row) => [...row.children].map(textOf))).toEqual([
      ['访问域名', 'files.example.test新增', '扩大'],
      ['执行时限', '30 秒→60 秒', '扩大'],
      ['依赖', 'httpx去掉'],
    ]);
    expect(rows.map((row) => row.classList.contains('is-expanded'))).toEqual([true, true, false]);
    expect(rows[0]?.querySelector('.el-tag--danger')).not.toBeNull();
  });

  it('says so in one line when nothing changes', () => {
    const { root, props } = mount(PermissionChanges, { diff: permissionDiff([]) });
    expect(textOf(root)).toBe('权限没有变化');
    expect(props.diff.changes).toEqual([]);
  });
});

describe('PermissionSummary', () => {
  afterEach(unmountAll);

  function rows(root: HTMLElement): Record<string, string> {
    return Object.fromEntries(
      [...root.querySelectorAll('dt')].map((term) => [
        textOf(term),
        textOf(term.nextElementSibling),
      ]),
    );
  }

  it('lists only the operations with side effects, limits, secrets and dependencies', () => {
    const { root } = mount(PermissionSummary, {
      permissions: permissions(),
      type: 'function',
      risk: 'L1',
    });
    expect(rows(root)).toEqual({
      风险等级: 'L1',
      访问域名: 'api.example.test',
      有副作用的操作: 'refund',
      执行时限: '60 秒',
      内存上限: '256 MB',
      要填的密钥: 'api_key',
      依赖: 'httpx',
    });
  });

  it('speaks of scripts for skills, writes 无 for nothing and warns about subprocesses', () => {
    const { root } = mount(PermissionSummary, {
      permissions: permissions({
        network: [],
        actions: [],
        secrets: [],
        runtime: [],
        subprocess: true,
      }),
      type: 'skill',
      risk: 'L3',
    });
    expect(rows(root)).toMatchObject({
      访问域名: '无',
      有副作用的脚本: '无',
      启动子进程: '允许',
      要填的密钥: '无',
      依赖: '无',
    });
    expect(root.querySelector('.el-tag--danger')?.textContent).toBe('L3');
  });
});
