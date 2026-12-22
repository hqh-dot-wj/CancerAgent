import messages from '@intlify/unplugin-vue-i18n/messages';
import { afterEach, describe, expect, it } from 'vitest';
import { i18n, setI18nLocale } from '@/plugins/i18n';
import {
  AUDIT_ACTIONS,
  AUDIT_CATEGORIES,
  AUDIT_RESOURCE_TYPES,
  type AuditCategory,
  categoryOf,
} from './catalog';

type Tree = Record<string, unknown>;

const LOCALES = ['zh-CN', 'en'] as const;
const ALL_ACTIONS = AUDIT_CATEGORIES.flatMap((category) => AUDIT_ACTIONS[category]);

/** 编译后的消息是 AST 对象（含 type 与 body）或函数；遇到它就是叶子 */
function isMessage(value: unknown): boolean {
  return typeof value !== 'object' || value === null || ('type' in value && 'body' in value);
}

function leafPaths(tree: unknown, prefix = ''): string[] {
  if (prefix && isMessage(tree)) {
    return [prefix];
  }
  return Object.entries(tree as Tree).flatMap(([key, value]) =>
    leafPaths(value, prefix ? `${prefix}.${key}` : key),
  );
}

function auditTree(locale: string, key: string): Tree {
  const audit = (messages as Record<string, Tree>)[locale]?.audit as Tree | undefined;
  return (audit?.[key] as Tree | undefined) ?? {};
}

describe('audit catalog', () => {
  afterEach(() => {
    setI18nLocale('zh-CN');
  });

  it('lists the 127 audited actions, each under its own category', () => {
    expect(ALL_ACTIONS).toHaveLength(127);
    expect(new Set(ALL_ACTIONS).size).toBe(ALL_ACTIONS.length);
    for (const category of Object.keys(AUDIT_ACTIONS) as AuditCategory[]) {
      for (const action of AUDIT_ACTIONS[category]) {
        expect(categoryOf(action), action).toBe(category);
      }
    }
  });

  it('does not mistake tracing span names for audit actions', () => {
    expect(ALL_ACTIONS).not.toContain('model_hub.chat');
    expect(ALL_ACTIONS).not.toContain('model_hub.embed');
  });

  it.each(LOCALES)('names every action, category and resource type in %s', (locale) => {
    setI18nLocale(locale);
    const { te } = i18n.global;
    for (const action of ALL_ACTIONS) {
      expect(te(`audit.actions.${action}`), action).toBe(true);
    }
    for (const category of AUDIT_CATEGORIES) {
      expect(te(`audit.categories.${category}`), category).toBe(true);
    }
    for (const type of AUDIT_RESOURCE_TYPES) {
      expect(te(`audit.resourceTypes.${type}`), type).toBe(true);
    }
  });

  it.each(LOCALES)('has no %s action names outside the catalog', (locale) => {
    expect(leafPaths(auditTree(locale, 'actions')).sort()).toEqual([...ALL_ACTIONS].sort());
    expect(Object.keys(auditTree(locale, 'categories')).sort()).toEqual(
      [...AUDIT_CATEGORIES].sort(),
    );
    expect(Object.keys(auditTree(locale, 'resourceTypes')).sort()).toEqual(
      [...AUDIT_RESOURCE_TYPES].sort(),
    );
  });
});
