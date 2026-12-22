import { EMPTY_VALUE } from '@agent-platform/shared';
import { afterEach, describe, expect, it } from 'vitest';
import { i18n, setI18nLocale } from '@/plugins/i18n';
import {
  actionFits,
  actionGroups,
  actionLabel,
  actorLabel,
  buildAuditFilters,
  categoryLabel,
  resourceParts,
  summaryEntries,
  toTimeRange,
  type Translator,
} from './format';

const zh: Translator = {
  t: (key) => i18n.global.t(key),
  te: (key) => i18n.global.te(key),
};

describe('labels', () => {
  afterEach(() => {
    setI18nLocale('zh-CN');
  });

  it('names known actions and falls back to the raw code', () => {
    expect(actionLabel('iam.group.member.add', zh)).toBe('添加部门成员');
    expect(actionLabel('iam.user.reset_password', zh)).toBe('重置密码');
    expect(actionLabel('knowledge.doc.upload', zh)).toBe('knowledge.doc.upload');
    // 只写到一半的 code 落在文案的分组节点上，也按未知处理
    expect(actionLabel('iam.user', zh)).toBe('iam.user');
    expect(categoryLabel('model_hub', zh)).toBe('模型中心');
    expect(categoryLabel('billing', zh)).toBe('billing');
  });

  it('follows the current locale', () => {
    setI18nLocale('en');
    expect(actionLabel('auth.login', zh)).toBe('Sign in');
  });

  it('shows the actor name for users and the type name otherwise', () => {
    const log = { actor_type: 'user', actor_name: '张三', actor_id: 'u1' } as const;
    expect(actorLabel(log, zh)).toBe('张三');
    expect(actorLabel({ ...log, actor_name: null }, zh)).toBe('u1');
    expect(actorLabel({ ...log, actor_name: null, actor_id: null }, zh)).toBe(EMPTY_VALUE);
    expect(actorLabel({ ...log, actor_type: 'anonymous' }, zh)).toBe('匿名');
    expect(actorLabel({ ...log, actor_type: 'system', actor_name: null }, zh)).toBe('系统');
  });

  it('shows the resource type with its name, or the id without a name', () => {
    const log = { resource_type: 'knowledge_base', resource_name: '制度库', resource_id: 'kb1' };
    expect(resourceParts(log, zh)).toEqual({ type: '知识库', name: '制度库' });
    expect(resourceParts({ ...log, resource_name: null }, zh)).toEqual({
      type: '知识库',
      name: 'kb1',
    });
    expect(resourceParts({ ...log, resource_type: 'unknown_thing' }, zh).type).toBe(
      'unknown_thing',
    );
    expect(
      resourceParts({ resource_type: null, resource_name: null, resource_id: null }, zh),
    ).toEqual({ type: '', name: EMPTY_VALUE });
  });
});

describe('summaryEntries', () => {
  it('keeps simple values inline and formats nested ones as JSON', () => {
    expect(
      summaryEntries({
        username: 'alice',
        level: 3,
        self: true,
        previous_level: null,
        user_ids: ['u1', 'u2'],
        filters: { actor: '张三' },
      }),
    ).toEqual([
      { key: 'username', value: 'alice', block: false },
      { key: 'level', value: '3', block: false },
      { key: 'self', value: 'true', block: false },
      { key: 'previous_level', value: EMPTY_VALUE, block: false },
      { key: 'user_ids', value: 'u1, u2', block: false },
      { key: 'filters', value: '{\n  "actor": "张三"\n}', block: true },
    ]);
    expect(summaryEntries({})).toEqual([]);
    expect(summaryEntries(null)).toEqual([]);
  });
});

describe('toTimeRange', () => {
  it('sends ISO times and makes the shown end second inclusive', () => {
    const start = new Date(2026, 11, 1, 0, 0, 0);
    const end = new Date(2026, 11, 20, 23, 59, 59);
    expect(toTimeRange([start, end])).toEqual({
      since: start.toISOString(),
      until: new Date(2026, 11, 21, 0, 0, 0).toISOString(),
    });
  });

  it('drops milliseconds before moving to the next second', () => {
    const start = new Date(2026, 0, 1);
    const end = new Date(2026, 0, 1, 12, 0, 0, 500);
    expect(toTimeRange([start, end]).until).toBe(new Date(2026, 0, 1, 12, 0, 1).toISOString());
  });

  it('sends nothing without a range', () => {
    expect(toTimeRange(null)).toEqual({});
    expect(toTimeRange(undefined)).toEqual({});
  });
});

describe('buildAuditFilters', () => {
  const empty = { actor: '' };

  it('drops empty values', () => {
    expect(buildAuditFilters({ ...empty, actor: '  ', category: '' }, {})).toEqual({
      actor: undefined,
      category: undefined,
      action: undefined,
      outcome: undefined,
      resource_type: undefined,
      resource_id: undefined,
    });
  });

  it('merges the controls with the fixed filters, fixed ones first', () => {
    expect(
      buildAuditFilters(
        { actor: ' 张三 ', category: 'iam', action: 'iam.grant.set', outcome: 'denied' },
        { resource_type: 'agent', resource_id: 'a1' },
      ),
    ).toMatchObject({
      actor: '张三',
      category: 'iam',
      action: 'iam.grant.set',
      outcome: 'denied',
      resource_type: 'agent',
      resource_id: 'a1',
    });
    expect(
      buildAuditFilters(
        { actor: 'x', resource_type: 'user' },
        { actor: 'u9', resource_type: 'tool' },
      ),
    ).toMatchObject({ actor: 'u9', resource_type: 'tool' });
  });
});

describe('actions dropdown', () => {
  it('keeps an action only when it belongs to the chosen category', () => {
    expect(actionFits('iam.user.create', undefined)).toBe(true);
    expect(actionFits('iam.user.create', 'iam')).toBe(true);
    expect(actionFits('iam.user.create', 'auth')).toBe(false);
  });

  it('groups by category and limits to the chosen one', () => {
    const all = actionGroups(undefined, '', zh);
    expect(all.map((group) => group.category)).toEqual([
      'auth',
      'iam',
      'authz',
      'audit',
      'model_hub',
      'toolhub',
      'knowledge',
      'agent',
      'runtime',
    ]);
    const auth = actionGroups('auth', '', zh);
    expect(auth).toHaveLength(1);
    expect(auth[0]?.label).toBe('登录认证');
    expect(auth[0]?.actions.map((option) => option.value)).toEqual([
      'auth.login',
      'auth.logout',
      'auth.password.change',
    ]);
  });

  it('matches the keyword against names and codes', () => {
    const byName = actionGroups(undefined, '部门', zh).flatMap((group) => group.actions);
    expect(byName.map((option) => option.value)).toContain('iam.group.member.add');
    const byCode = actionGroups(undefined, 'GRANT.S', zh).flatMap((group) => group.actions);
    expect(byCode.map((option) => option.value)).toEqual(['iam.grant.set']);
    expect(actionGroups('auth', '部门', zh)).toEqual([]);
  });
});
