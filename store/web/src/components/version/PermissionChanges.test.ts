import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { mount } from '@vue/test-utils';
import { afterEach, describe, expect, it } from 'vitest';
import type { PermissionChange } from '@/api/types';
import { i18n, setI18nLocale } from '@/plugins/i18n';
import PermissionChanges from './PermissionChanges.vue';

interface VectorCase {
  name: string;
  changes: PermissionChange[];
}

/** 后端和平台共用的向量：后端按它算变化，这里按它检查显示 */
const VECTORS = resolve('../../docs/api/agentpkg/vectors/permissions.json');
const { cases } = JSON.parse(readFileSync(VECTORS, 'utf8')) as { cases: VectorCase[] };

function rowsOf(changes: PermissionChange[]) {
  const wrapper = mount(PermissionChanges, { props: { changes }, global: { plugins: [i18n] } });
  return wrapper.findAll('li');
}

function makeChange(overrides: Partial<PermissionChange>): PermissionChange {
  return {
    kind: 'network',
    change: 'added',
    name: null,
    before: null,
    after: null,
    expanded: false,
    ...overrides,
  };
}

afterEach(() => setI18nLocale('zh-CN'));

describe('权限变化', () => {
  it.each(cases.map((item) => [item.name, item.changes] as const))(
    '向量 %s：每项一行，扩大的标红并写上「扩大」，别的不标',
    (_, changes) => {
      const rows = rowsOf(changes);
      expect(rows.map((row) => row.classes('is-expanded'))).toEqual(
        changes.map((change) => change.expanded),
      );
      expect(rows.map((row) => row.text().endsWith('扩大'))).toEqual(
        changes.map((change) => change.expanded),
      );
      rows.forEach((row) => expect(row.text()).not.toMatch(/permissions\.|null|undefined/));
    },
  );

  it.each([
    [{ kind: 'risk', change: 'changed', before: 'L1', after: 'L2' }, '变更风险等级L1→L2'],
    [{ kind: 'network', change: 'added', name: 'a.example.test' }, '新增访问域名a.example.test'],
    [{ kind: 'network', change: 'removed', name: 'a.example.test' }, '去掉访问域名a.example.test'],
    [
      { kind: 'subprocess', change: 'changed', before: false, after: true },
      '变更启动子进程不允许→允许',
    ],
    [{ kind: 'timeout', change: 'changed', before: 30, after: 60 }, '变更执行时限30 秒→60 秒'],
    [{ kind: 'memory', change: 'changed', before: 256, after: 512 }, '变更内存上限256 MB→512 MB'],
    [
      { kind: 'action', change: 'changed', name: 'publish', before: false, after: true },
      '变更操作publish无副作用→有副作用',
    ],
    [{ kind: 'action', change: 'added', name: 'read', after: false }, '新增操作read无副作用'],
    [{ kind: 'action', change: 'removed', name: 'send', before: true }, '去掉操作send有副作用'],
    [{ kind: 'secret', change: 'added', name: 'api_key' }, '新增密钥配置api_key'],
    [{ kind: 'runtime', change: 'removed', name: 'httpx>=0.27' }, '去掉依赖httpx>=0.27'],
  ] as const)('%o 写成「%s」', (overrides, text) => {
    expect(
      rowsOf([makeChange(overrides)])[0]
        ?.text()
        .replaceAll(/\s*→\s*/g, '→'),
    ).toBe(text);
  });

  it('英文界面用英文', () => {
    setI18nLocale('en');
    const changes = [makeChange({ name: 'a.example.test', expanded: true })];
    expect(rowsOf(changes)[0]?.text()).toBe('AddedDomaina.example.testExpanded');
  });

  it('名称里的标记只当文字，看不见的字符标出来', () => {
    const [row] = rowsOf([makeChange({ name: '<b>x</b>\u200B' })]);
    expect(row?.text()).toContain('<b>x</b>[U+200B]');
    expect(row?.find('b').exists()).toBe(false);
  });
});
