import { describe, expect, it } from 'vitest';
import { i18n, setPortalLocale } from './i18n';

/** 前台文案不分领域：locales/zh-CN.yaml 与 en.yaml 两个文件，键与占位符要一致 */

type Tree = Record<string, unknown>;

const files = import.meta.glob<Tree>('../../locales/*.yaml', { eager: true, import: 'default' });

function fileOf(locale: string): Tree {
  return files[`../../locales/${locale}.yaml`] ?? {};
}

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

describe('portal locales', () => {
  it('has zh-CN and en only', () => {
    expect(Object.keys(files).sort()).toEqual([
      '../../locales/en.yaml',
      '../../locales/zh-CN.yaml',
    ]);
  });

  it('defines the same keys and placeholders in zh-CN and en', () => {
    const zh = leaves(fileOf('zh-CN'));
    const en = leaves(fileOf('en'));
    expect(zh.size).toBeGreaterThan(0);
    expect([...en.keys()].sort()).toEqual([...zh.keys()].sort());
    for (const [key, message] of zh) {
      expect(placeholders(en.get(key)), key).toEqual(placeholders(message));
    }
  });

  it('has the error texts the shared problem formatter looks up', () => {
    for (const locale of ['zh-CN', 'en'] as const) {
      setPortalLocale(locale);
      for (const key of ['errors.unknown', 'errors.network', 'errors.withRequestId']) {
        expect(i18n.global.te(key), `${locale}: ${key}`).toBe(true);
      }
    }
    setPortalLocale('zh-CN');
  });
});
