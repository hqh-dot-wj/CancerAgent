import { EMPTY_VALUE } from '@agent-platform/shared';
import { afterEach, describe, expect, it } from 'vitest';
import { defineComponent, h } from 'vue';
import type { RunStepOut } from '@/api/agentRuns';
import { i18n, setI18nLocale } from '@/plugins/i18n';
import { mount, unmountAll } from '@/testing';
import { collectInputs, syncValues } from './inputForm';
import RunReadouts from './RunReadouts.vue';
import {
  clockTime,
  foldText,
  formatValue,
  orderSteps,
  RUN_ERROR_CODES,
  STATUS_TONE,
} from './runFormat';
import { useRunText } from './runText';
import { field, stepOut } from './testing/fixtures';

const LOCALES = ['zh-CN', 'en'] as const;
// 调试面板自己的接口错误码（admin-agent-v1.md 第 5.1、15 节）和后端后加的几个
const API_ERRORS = [
  'RUN_NOT_FOUND',
  'RUN_STEP_NOT_FOUND',
  'RUN_NOT_PAUSED',
  'PENDING_ITEM_NOT_FOUND',
  'RUN_ALREADY_ENDED',
  'RUN_INPUT_INVALID',
  'HUMAN_INPUT_INVALID',
  'BASE_RUN_INCOMPATIBLE',
  'DEBUG_RUN_LIMIT',
  'DEBUG_MODE_UNSUPPORTED',
  'RUNTIME_UNINITIALIZED',
  'DEBUG_NODE_INVALID',
  'AGENT_NODE_NOT_FOUND',
];

function missing(keys: readonly string[]): string[] {
  return LOCALES.flatMap((locale) =>
    keys.filter((key) => !i18n.global.te(key, locale)).map((key) => `${locale}: ${key}`),
  );
}

type RunText = ReturnType<typeof useRunText>;

/** useRunText 要在组件 setup 里调用 */
function runText(): RunText {
  let text: RunText | undefined;
  mount(
    defineComponent({
      setup() {
        text = useRunText();
        return () => h('span');
      },
    }),
    {},
  );
  if (!text) {
    throw new Error('useRunText 没有返回');
  }
  return text;
}

function step(id: string, parent: string | null = null): RunStepOut {
  return stepOut({ id, parent_step_id: parent });
}

describe('run texts', () => {
  afterEach(() => {
    unmountAll();
    setI18nLocale('zh-CN');
  });

  it('has a text for every run error code, status and API error in both locales', () => {
    expect(RUN_ERROR_CODES.length).toBeGreaterThan(0);
    expect(missing(RUN_ERROR_CODES.map((code) => `agentRuns.errorCodes.${code}`))).toEqual([]);
    expect(missing(Object.keys(STATUS_TONE).map((status) => `agentRuns.status.${status}`))).toEqual(
      [],
    );
    expect(missing(API_ERRORS.map((code) => `errors.${code}`))).toEqual([]);
  });

  it('formats durations, counts and costs', () => {
    const text = runText();
    expect([320, 3200, 59_940, 125_000].map(text.duration)).toEqual([
      '320 ms',
      '3.2 秒',
      '59.9 秒',
      '2 分 5 秒',
    ]);
    expect([null, undefined, -1].map(text.duration)).toEqual([
      EMPTY_VALUE,
      EMPTY_VALUE,
      EMPTY_VALUE,
    ]);
    expect(text.count(1024)).toBe('1,024');
    expect(text.cost(0.01234)).toBe('0.0123');
    expect(text.errorText({ code: 'RUN_TIMEOUT', message: 'run timed out' })).toBe(
      i18n.global.t('agentRuns.errorCodes.RUN_TIMEOUT'),
    );
    expect(text.errorText({ code: 'NEW_CODE', message: '后端的说明' })).toBe('后端的说明');
    expect(text.errorText(null)).toBe('');
  });

  it('writes readouts as the metric name and the value', () => {
    const usage = { input_tokens: 1024, output_tokens: 256, cost_cny: 0.012 };
    const { root } = mount(RunReadouts, { elapsedMs: 3200, usage });
    expect(
      [...root.querySelectorAll('.run-readouts__item')].map((item) => item.textContent),
    ).toEqual(['耗时 3.2 秒', '输入 1,024 tokens', '输出 256 tokens', '花费 0.012 元']);
    unmountAll();

    setI18nLocale('en');
    const english = mount(RunReadouts, { elapsedMs: 3200, usage });
    expect(english.root.textContent).toContain('Cost 0.012 CNY');
    unmountAll();

    const none = mount(RunReadouts, {});
    expect(none.root.querySelector('.run-readouts')).toBeNull();
  });
});

describe('run format', () => {
  it('puts the steps of a container under it and keeps strays at the end', () => {
    const ordered = orderSteps([
      step('a'),
      step('loop'),
      step('b'),
      step('loop-1', 'loop'),
      step('inner', 'loop-1'),
      step('stray', 'gone'),
      step('x', 'y'),
      step('y', 'x'),
    ]);
    expect(ordered.map((row) => `${row.id}@${row.depth}`)).toEqual([
      'a@0',
      'loop@0',
      'loop-1@1',
      'inner@2',
      'b@0',
      'stray@0',
      // 成环的只放一次，补在最后
      'x@0',
      'y@1',
    ]);
  });

  it('shows strings as they are and structures as formatted JSON', () => {
    expect(formatValue('第一行\n第二行')).toBe('第一行\n第二行');
    expect(formatValue({ a: [1] })).toBe('{\n  "a": [\n    1\n  ]\n}');
    expect(formatValue(0)).toBe('0');
    expect(formatValue(false)).toBe('false');
    expect([null, undefined, ''].map(formatValue)).toEqual([EMPTY_VALUE, EMPTY_VALUE, EMPTY_VALUE]);
  });

  it('folds long values to their first lines or characters', () => {
    const lines = Array.from({ length: 8 }, (_, index) => `第 ${index + 1} 行`).join('\n');
    expect(foldText(lines)).toEqual({
      text: `${lines.split('\n').slice(0, 6).join('\n')}…`,
      folded: true,
    });
    const long = 'x'.repeat(401);
    expect(foldText(long)).toEqual({ text: `${'x'.repeat(400)}…`, folded: true });
    expect(foldText('短')).toEqual({ text: '短', folded: false });
  });

  it('shows the clock time of a step, or a dash', () => {
    const at = '2026-12-22T02:03:04Z';
    expect(clockTime(at)).toBe(new Date(at).toTimeString().slice(0, 8));
    expect([null, undefined, 'not a time'].map(clockTime)).toEqual([
      EMPTY_VALUE,
      EMPTY_VALUE,
      EMPTY_VALUE,
    ]);
  });
});

describe('debug inputs', () => {
  const name = field('name', 'string', { label: '名称' });
  const count = field('count', 'number', { default: { value: 3 } });
  const formal = field('formal', 'boolean');
  const tags = field('tags', 'array[string]');

  it('fills defaults, keeps values that still fit and drops removed fields', () => {
    expect(syncValues([name, count, formal, tags], {})).toEqual({
      name: '',
      count: 3,
      formal: false,
      tags: [],
    });
    const current = { name: '旧值', count: 'not a number', gone: 1 };
    expect(syncValues([name, count], current)).toEqual({ name: '旧值', count: 3 });
    expect(syncValues([field('name', 'number')], current)).toEqual({ name: null });
  });

  it('sends only what was filled in', () => {
    const fields = [name, count, formal, tags];
    expect(
      collectInputs(fields, { name: '', count: null, formal: false, tags: [], other: 1 }),
    ).toEqual({
      formal: false,
    });
    expect(collectInputs(fields, { name: '甲', count: 0, tags: ['a'] })).toEqual({
      name: '甲',
      count: 0,
      tags: ['a'],
    });
  });
});
