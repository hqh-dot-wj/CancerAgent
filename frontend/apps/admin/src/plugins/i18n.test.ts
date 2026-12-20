import messages from '@intlify/unplugin-vue-i18n/messages';
import { describe, expect, it } from 'vitest';

/**
 * 文案按领域分文件：locales/zh-CN.yaml 是全局与通用（F1），locales/<领域>/zh-CN.yaml 归各领域。
 * 这里保证：每个目录中英文齐全且键与占位符一致、领域文件只写自己的顶层键、同一个键只在一个文件里定义，
 * 以及所有文件都被插件按语言合并进运行时消息。
 */

type Tree = Record<string, unknown>;

const LOCALES = ['en', 'zh-CN'];
const SHARED_TOP_LEVEL = 'errors';
const PREFIX = '../../locales/';

const files = import.meta.glob<Tree>('../../locales/**/*.yaml', { eager: true, import: 'default' });

interface LocaleFile {
  path: string;
  domain: string;
  locale: string;
  tree: Tree;
}

const localeFiles: LocaleFile[] = Object.entries(files).map(([path, tree]) => {
  const parts = path.slice(PREFIX.length).split('/');
  const file = parts.pop() ?? '';
  return { path, domain: parts.join('/'), locale: file.replace(/\.ya?ml$/, ''), tree };
});

const domains = [...new Set(localeFiles.map((file) => file.domain))].sort();

/** 编译后的消息是 AST 对象（含 type 与 body）；遇到它或原始值就是叶子 */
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

function placeholders(message: unknown): string[] {
  const source =
    typeof message === 'string' ? message : (message as { loc?: { source?: unknown } }).loc?.source;
  if (typeof source !== 'string') {
    return [];
  }
  return [...source.matchAll(/\{\s*(\w+)\s*\}/g)].map((match) => match[1] ?? '').sort();
}

function fileOf(domain: string, locale: string): LocaleFile | undefined {
  return localeFiles.find((file) => file.domain === domain && file.locale === locale);
}

function lookup(tree: unknown, key: string): unknown {
  return key.split('.').reduce<unknown>((node, part) => (node as Tree | undefined)?.[part], tree);
}

describe('admin locales', () => {
  it('has the global files and the domain folders', () => {
    expect(domains).toEqual(expect.arrayContaining(['', 'iam', 'audit', 'grant']));
  });

  it.each(domains)('folder "%s" has both zh-CN.yaml and en.yaml', (domain) => {
    const locales = localeFiles.filter((file) => file.domain === domain).map((file) => file.locale);
    expect(locales.sort()).toEqual(LOCALES);
  });

  it.each(domains)(
    'folder "%s" defines the same keys and placeholders in zh-CN and en',
    (domain) => {
      const zh = leaves(fileOf(domain, 'zh-CN')?.tree ?? {});
      const en = leaves(fileOf(domain, 'en')?.tree ?? {});
      expect([...en.keys()].sort()).toEqual([...zh.keys()].sort());
      for (const [key, message] of zh) {
        expect(placeholders(en.get(key)), key).toEqual(placeholders(message));
      }
    },
  );

  it('domain files only use their own top-level key and errors', () => {
    for (const file of localeFiles.filter((item) => item.domain !== '')) {
      const allowed = [file.domain, SHARED_TOP_LEVEL];
      for (const key of Object.keys(file.tree)) {
        expect(allowed, `${file.path}: ${key}`).toContain(key);
      }
    }
  });

  it('global files leave domain top-level keys to the domain folders', () => {
    for (const file of localeFiles.filter((item) => item.domain === '')) {
      for (const domain of domains.filter(Boolean)) {
        expect(Object.keys(file.tree), file.path).not.toContain(domain);
      }
    }
  });

  it('defines each key in only one file per locale', () => {
    const owners = new Map<string, string>();
    for (const file of localeFiles) {
      for (const key of leaves(file.tree).keys()) {
        const id = `${file.locale}:${key}`;
        expect(owners.get(id), `${key} in ${file.path}`).toBeUndefined();
        owners.set(id, file.path);
      }
    }
  });

  it('merges every file into the runtime messages of its locale', () => {
    const runtime = messages as Record<string, Tree>;
    expect(Object.keys(runtime).sort()).toEqual(LOCALES);
    for (const file of localeFiles) {
      for (const key of leaves(file.tree).keys()) {
        expect(lookup(runtime[file.locale], key), `${file.path}: ${key}`).toBeDefined();
      }
      for (const top of Object.keys(file.tree)) {
        expect(runtime[file.locale], file.path).toHaveProperty(top);
      }
    }
  });
});
