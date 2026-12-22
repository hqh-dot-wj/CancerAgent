import { describe, expect, it } from 'vitest';
import type { MigrationOut, MigrationStatus } from '@/api/knowledgeSpaces';
import {
  etaParts,
  evalCaseCount,
  evalMetrics,
  formatMetric,
  hasOpen,
  hasRunning,
  migrationActions,
  migrationFailureText,
  progressPercent,
  retainedSpaceId,
  retentionOf,
  statusChanged,
  statusIndex,
  sweepShown,
} from './migrationRules';

function migration(id: string, status: MigrationStatus, extra: Partial<MigrationOut> = {}) {
  return { id, status, from_space_id: 1, to_space_id: 2, ...extra } as MigrationOut;
}

function report(oldMetrics: unknown, newMetrics: unknown, maxDrop: unknown = 0.02) {
  return { metrics: { max_drop: maxDrop, old: oldMetrics, new: newMetrics }, old: {}, new: {} };
}

describe('migrationActions', () => {
  // 同后端 app/knowledge/spaces/state.py 的 TRANSITIONS
  it.each<[MigrationStatus, string[]]>([
    ['preparing', ['cancel']],
    ['backfilling', ['cancel']],
    ['verifying', ['cancel']],
    ['ready', ['switch', 'cancel']],
    ['switched', ['rollback', 'retire']],
    ['rolled_back', ['retire']],
    ['failed', ['retry', 'cancel']],
    ['retired', []],
    ['canceled', []],
  ])('%s → %j', (status, actions) => {
    expect(migrationActions(status)).toEqual(actions);
  });

  it('allows nothing for a missing status', () => {
    expect(migrationActions(undefined)).toEqual([]);
  });
});

describe('running and open migrations', () => {
  it('polls only while the backend is moving a migration forward', () => {
    expect(hasRunning([migration('a', 'retired'), migration('b', 'backfilling')])).toBe(true);
    expect(hasRunning([migration('a', 'ready'), migration('b', 'switched')])).toBe(false);
    expect(hasRunning([])).toBe(false);
  });

  it('treats everything but retired and canceled as holding the knowledge base', () => {
    expect(hasOpen([migration('a', 'retired'), migration('b', 'canceled')])).toBe(false);
    expect(hasOpen([migration('a', 'failed')])).toBe(true);
    expect(hasOpen([migration('a', 'rolled_back')])).toBe(true);
  });
});

describe('progress', () => {
  it('rounds down and caps at 100 because done is an estimate while backfilling', () => {
    expect(progressPercent(1, 3)).toBe(33);
    expect(progressPercent(0, 10)).toBe(0);
    expect(progressPercent(12, 10)).toBe(100);
  });

  it('counts a knowledge base without chunks as done', () => {
    expect(progressPercent(0, 0)).toBe(100);
    expect(progressPercent(undefined, undefined)).toBe(100);
  });

  it('shows the sweep round only for later rounds of a running migration', () => {
    expect(sweepShown(migration('a', 'backfilling', { sweep_round: 2 }))).toBe(true);
    expect(sweepShown(migration('a', 'backfilling', { sweep_round: 0 }))).toBe(false);
    expect(sweepShown(migration('a', 'ready', { sweep_round: 2 }))).toBe(false);
    expect(sweepShown({} as MigrationOut)).toBe(false);
  });
});

describe('retention', () => {
  it('keeps the old space after a switch and the new one after a rollback', () => {
    expect(retainedSpaceId(migration('a', 'switched'))).toBe(1);
    expect(retainedSpaceId(migration('a', 'rolled_back'))).toBe(2);
    expect(retainedSpaceId(migration('a', 'ready'))).toBeUndefined();
  });

  it('finds the migration that holds the previous space', () => {
    const retired = migration('old', 'retired', { from_space_id: 2, to_space_id: 1 });
    const switched = migration('now', 'switched', { retire_after: '2026-12-28T00:00:00Z' });
    expect(retentionOf([switched, retired], 1)).toBe(switched);
    expect(retentionOf([switched, retired], 3)).toBeUndefined();
    expect(retentionOf([switched], null)).toBeUndefined();
  });
});

describe('statusChanged', () => {
  it('reports a status change of a migration seen before', () => {
    const before = statusIndex([migration('a', 'backfilling'), migration('b', 'retired')]);
    expect(statusChanged(before, [migration('a', 'verifying'), migration('b', 'retired')])).toBe(
      true,
    );
    expect(statusChanged(before, [migration('a', 'backfilling')])).toBe(false);
  });

  it('ignores migrations it has not seen yet (first load, next page)', () => {
    expect(statusChanged(new Map(), [migration('a', 'ready')])).toBe(false);
    const before = statusIndex([migration('a', 'ready')]);
    expect(statusChanged(before, [migration('c', 'switched')])).toBe(false);
  });
});

describe('evalMetrics', () => {
  const OLD = { recall_at_5: 0.8, mrr: 0.7, vector_recall_at_5: 0.6 };

  it('lists Recall@5 and MRR, old → new, colored by whether each drop is within max_drop', () => {
    const metrics = evalMetrics({
      eval_passed: false,
      eval_report: report(OLD, { recall_at_5: 0.79, mrr: 0.6 }),
    });
    expect(metrics).toEqual([
      { key: 'recall_at_5', before: 0.8, after: 0.79, tone: 'success' },
      { key: 'mrr', before: 0.7, after: 0.6, tone: 'danger' },
    ]);
  });

  it('counts a drop of exactly max_drop as passing, like the backend', () => {
    const [recall] = evalMetrics({
      eval_passed: true,
      eval_report: report({ recall_at_5: 0.72, mrr: 0.5 }, { recall_at_5: 0.7, mrr: 0.5 }),
    });
    expect(recall?.tone).toBe('success');
  });

  it('falls back to eval_passed when max_drop is missing', () => {
    const metrics = evalMetrics({
      eval_passed: false,
      eval_report: report(OLD, OLD, null),
    });
    expect(metrics.map((metric) => metric.tone)).toEqual(['danger', 'danger', 'info']);
  });

  it('lists vector Recall@5 after the judged two, without judging it', () => {
    const metrics = evalMetrics({
      eval_passed: true,
      eval_report: report(OLD, { recall_at_5: 0.8, mrr: 0.7, vector_recall_at_5: 0.3 }),
    });
    expect(metrics.map((metric) => [metric.key, metric.tone])).toEqual([
      ['recall_at_5', 'success'],
      ['mrr', 'success'],
      ['vector_recall_at_5', 'info'],
    ]);
  });

  it('does not judge when the backend did not (no cases could be evaluated)', () => {
    const metrics = evalMetrics({ eval_passed: null, eval_report: report(OLD, OLD) });
    expect(metrics.map((metric) => metric.tone)).toEqual(['info', 'info', 'info']);
  });

  it('reads how many cases the new space was evaluated on', () => {
    expect(
      evalCaseCount({ eval_report: report(OLD, { case_count: 20, evaluated_count: 18 }) }),
    ).toEqual({ evaluated: 18, total: 20 });
    expect(evalCaseCount({ eval_report: report(OLD, { case_count: 5 }) })).toEqual({
      evaluated: 5,
      total: 5,
    });
    expect(evalCaseCount({ eval_report: report(OLD, OLD) })).toBeNull();
    expect(evalCaseCount({ eval_report: null })).toBeNull();
  });

  it('skips whatever is missing or malformed', () => {
    expect(evalMetrics({ eval_passed: null, eval_report: null })).toEqual([]);
    expect(evalMetrics({ eval_passed: null, eval_report: { attempts: 1 } })).toEqual([]);
    expect(evalMetrics({ eval_passed: true, eval_report: { metrics: [] } })).toEqual([]);
    expect(evalMetrics({} as MigrationOut)).toEqual([]);
    const partial = evalMetrics({
      eval_passed: true,
      eval_report: report({ recall_at_5: 0.8, mrr: 'x' }, { recall_at_5: 0.8, mrr: 0.7 }),
    });
    expect(partial.map((metric) => metric.key)).toEqual(['recall_at_5']);
  });

  it('formats metrics with three decimals', () => {
    expect(formatMetric(0.8)).toBe('0.800');
    expect(formatMetric(0.12345)).toBe('0.123');
  });
});

describe('etaParts', () => {
  it('rounds up to minutes and splits off hours, with nothing under a minute', () => {
    expect(etaParts(30)).toBeNull();
    expect(etaParts(60)).toEqual({ hours: 0, minutes: 1 });
    expect(etaParts(61)).toEqual({ hours: 0, minutes: 2 });
    expect(etaParts(780)).toEqual({ hours: 0, minutes: 13 });
    expect(etaParts(3600 + 300)).toEqual({ hours: 1, minutes: 5 });
  });
});

describe('migrationFailureText', () => {
  const i18n = {
    t: (key: string) => `<${key}>`,
    te: (key: string) => key === 'kbSpaces.failure.EVAL_FAILED',
  };

  it('uses its own wording, then the code, and appends the detail', () => {
    expect(migrationFailureText({ error_code: 'EVAL_FAILED', error_detail: null }, i18n)).toBe(
      '<kbSpaces.failure.EVAL_FAILED>',
    );
    expect(migrationFailureText({ error_code: 'X_CODE', error_detail: 'boom' }, i18n)).toBe(
      'X_CODE · boom',
    );
  });
});
