import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import messages from '@intlify/unplugin-vue-i18n/messages';
import { describe, expect, it } from 'vitest';

/**
 * 文案按领域分文件：locales/<语言>.yaml 是全局的，locales/<领域>/<语言>.yaml 归各领域。这里保证
 * 中英文齐全、键和占位符一致；代码里用到的键都有文案，没用到的不留；契约里的枚举都有文案。
 */

type Tree = Record<string, unknown>;

const LOCALES = ['en', 'zh-CN'];
const PREFIX = '../../locales/';

const files = import.meta.glob<Tree>('../../locales/**/*.yaml', { eager: true, import: 'default' });
const sources = import.meta.glob<string>(
  ['../**/*.{ts,vue}', '!../**/*.test.ts', '!../testing/**'],
  {
    eager: true,
    import: 'default',
    query: '?raw',
  },
);

interface LocaleFile {
  path: string;
  domain: string;
  locale: string;
  tree: Tree;
}

const localeFiles: LocaleFile[] = Object.entries(files).map(([path, tree]) => {
  const parts = path.slice(PREFIX.length).split('/');
  const file = parts.pop() ?? '';
  return { path, domain: parts.join('/'), locale: file.replace(/\.yaml$/, ''), tree };
});
const domains = [...new Set(localeFiles.map((file) => file.domain))].sort();

/** 编译后的消息是带 type、body 的对象；遇到它或者原始值就是叶子 */
function isMessage(value: unknown): boolean {
  return typeof value !== 'object' || value === null || ('type' in value && 'body' in value);
}

function leaves(
  tree: unknown,
  prefix = '',
  out = new Map<string, unknown>(),
): Map<string, unknown> {
  if (prefix && isMessage(tree)) {
    out.set(prefix, tree);
    return out;
  }
  for (const [key, value] of Object.entries(tree as Tree)) {
    leaves(value, prefix ? `${prefix}.${key}` : key, out);
  }
  return out;
}

function sourceOf(message: unknown): string {
  const source =
    typeof message === 'string' ? message : (message as { loc?: { source?: unknown } }).loc?.source;
  return typeof source === 'string' ? source : '';
}

function placeholders(message: unknown): string[] {
  return [...sourceOf(message).matchAll(/\{\s*(\w+)\s*\}/g)].map((match) => match[1] ?? '').sort();
}

function treeOf(domain: string, locale: string): Tree {
  return localeFiles.find((file) => file.domain === domain && file.locale === locale)?.tree ?? {};
}

const runtime = messages as Record<string, Tree>;
const keys = new Set(leaves(runtime['zh-CN']).keys());

describe('两份语言文件', () => {
  it.each(domains)('「%s」目录中英文都有，键和占位符一致', (domain) => {
    const locales = localeFiles.filter((file) => file.domain === domain).map((file) => file.locale);
    expect(locales.sort()).toEqual(LOCALES);
    const zh = leaves(treeOf(domain, 'zh-CN'));
    const en = leaves(treeOf(domain, 'en'));
    expect([...en.keys()].sort()).toEqual([...zh.keys()].sort());
    for (const [key, message] of zh) {
      expect(placeholders(en.get(key)), key).toEqual(placeholders(message));
      expect(sourceOf(message), key).not.toBe('');
      expect(sourceOf(en.get(key)), key).not.toBe('');
    }
  });

  it('同一个键只在一个文件里写，合并时不会互相盖掉', () => {
    const owners = new Map<string, string>();
    for (const file of localeFiles) {
      for (const key of leaves(file.tree).keys()) {
        const id = `${file.locale}:${key}`;
        expect(owners.get(id), `${key} 在 ${file.path}`).toBeUndefined();
        owners.set(id, file.path);
      }
    }
    expect(owners.size).toBe(keys.size * LOCALES.length);
  });

  it('每个文件都合并进了运行时的消息', () => {
    expect(Object.keys(runtime).sort()).toEqual(LOCALES);
    for (const file of localeFiles) {
      const merged = leaves(runtime[file.locale]);
      for (const key of leaves(file.tree).keys()) {
        expect(merged.has(key), `${file.path}：${key}`).toBe(true);
      }
    }
  });
});

describe('代码里用到的键', () => {
  const code = Object.values(sources).join('\n');
  const tops = [...new Set([...keys].map((key) => key.split('.')[0]))].join('|');
  /** 写死的键，如 'common.retry'；'manifest.json' 是包里的文件名，不是键 */
  const literals = [...code.matchAll(new RegExp(`'((?:${tops})\\.[\\w.]+)'`, 'g'))]
    .map((match) => match[1] ?? '')
    .filter((literal) => literal !== 'manifest.json');
  /** 拼出来的键的开头，如 `packages.status.${status}` 的 packages.status. */
  const prefixes = [...code.matchAll(new RegExp(`\`((?:${tops})\\.(?:\\w+\\.)*)\\$\\{`, 'g'))].map(
    (match) => match[1] ?? '',
  );

  it('都有文案', () => {
    expect(literals.length).toBeGreaterThan(0);
    expect(literals.filter((key) => !keys.has(key))).toEqual([]);
    const known = [...keys];
    expect(prefixes.filter((prefix) => !known.some((key) => key.startsWith(prefix)))).toEqual([]);
  });

  it('没有用不到的文案', () => {
    const used = new Set(literals);
    const unused = [...keys].filter(
      (key) => !used.has(key) && !prefixes.some((prefix) => key.startsWith(prefix)),
    );
    expect(unused).toEqual([]);
  });
});

describe('契约里的枚举都有文案', () => {
  const contract = JSON.parse(
    readFileSync(resolve('../../docs/api/store-openapi.json'), 'utf8'),
  ) as { components: { schemas: Record<string, { enum?: string[] }> } };

  it.each([
    ['AccountKind', 'accounts.kind'],
    ['StaffRole', 'accounts.staffRole'],
    ['ActiveStatus', 'accounts.status'],
    ['ActiveStatus', 'publishers.status'],
    ['MemberRole', 'members.role'],
    ['NamespaceStatus', 'namespaces.status'],
    ['PackageType', 'packages.type'],
    ['VersionStatus', 'packages.status'],
    ['CheckResult', 'checks.result'],
    ['FindingLevel', 'checks.level'],
    ['FileChangeKind', 'diff.change'],
    ['ReviewReason', 'reviews.reason'],
    ['ReviewDecision', 'review.decision'],
    ['ChecklistItem', 'review.checklist'],
    ['RevokeReason', 'revoke.reason'],
  ])('%s → %s', (schema, prefix) => {
    const values = contract.components.schemas[schema]?.enum ?? [];
    expect(values.length).toBeGreaterThan(0);
    expect(values.filter((value) => !keys.has(`${prefix}.${value}`))).toEqual([]);
  });
});
