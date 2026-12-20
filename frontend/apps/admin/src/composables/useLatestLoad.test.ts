import { describe, expect, it, vi } from 'vitest';
import { effectScope } from 'vue';
import { useLatestLoad } from './useLatestLoad';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('useLatestLoad', () => {
  it('applies the result and tracks loading', async () => {
    const load = useLatestLoad();
    const apply = vi.fn();
    const pending = load.run(async () => ['a'], apply);
    expect(load.loading).toBe(true);

    await pending;
    expect(apply).toHaveBeenCalledWith(['a']);
    expect(load.loading).toBe(false);
    expect(load.failed).toBe(false);
  });

  it('keeps only the latest result when an older response comes back later', async () => {
    const load = useLatestLoad();
    const older = deferred<string>();
    const newer = deferred<string>();
    const applied: string[] = [];
    const first = load.run(
      () => older.promise,
      (value) => applied.push(value),
    );
    const second = load.run(
      () => newer.promise,
      (value) => applied.push(value),
    );

    newer.resolve('new');
    await second;
    older.resolve('old');
    await first;

    expect(applied).toEqual(['new']);
    expect(load.loading).toBe(false);
  });

  it('stays loading until the latest request is back', async () => {
    const load = useLatestLoad();
    const older = deferred<string>();
    const newer = deferred<string>();
    const first = load.run(() => older.promise, vi.fn());
    const second = load.run(() => newer.promise, vi.fn());

    older.resolve('old');
    await first;
    expect(load.loading).toBe(true);
    newer.resolve('new');
    await second;
    expect(load.loading).toBe(false);
  });

  it('ignores failures of superseded requests', async () => {
    const onError = vi.fn();
    const load = useLatestLoad({ onError });
    const older = deferred<string>();
    const first = load.run(() => older.promise, vi.fn());
    await load.run(async () => 'new', vi.fn());

    older.reject(new Error('late failure'));
    await first;
    expect(onError).not.toHaveBeenCalled();
    expect(load.failed).toBe(false);
    expect(load.error).toBeUndefined();
  });

  it('records the latest failure until the next load', async () => {
    const onError = vi.fn();
    const load = useLatestLoad({ onError });
    const failure = new Error('boom');
    const apply = vi.fn();
    await load.run(() => Promise.reject(failure), apply);

    expect(apply).not.toHaveBeenCalled();
    expect(load.failed).toBe(true);
    expect(load.error).toBe(failure);
    expect(onError).toHaveBeenCalledExactlyOnceWith(failure);

    const retry = load.run(async () => 'ok', apply);
    expect(load.failed).toBe(false);
    expect(load.error).toBeUndefined();
    await retry;
    expect(apply).toHaveBeenCalledWith('ok');
  });

  it('aborts the request it replaces', async () => {
    const load = useLatestLoad();
    const signals: AbortSignal[] = [];
    const never = (signal: AbortSignal) => {
      signals.push(signal);
      return new Promise<string>(() => {});
    };
    void load.run(never, vi.fn());
    void load.run(never, vi.fn());

    expect(signals.map((signal) => signal.aborted)).toEqual([true, false]);
  });

  it('aborts and drops the result when its component goes away', async () => {
    const scope = effectScope();
    const load = scope.run(() => useLatestLoad());
    const pending = deferred<string>();
    let signal: AbortSignal | undefined;
    const apply = vi.fn();
    const running = load?.run((current) => {
      signal = current;
      return pending.promise;
    }, apply);

    scope.stop();
    pending.resolve('late');
    await running;
    expect(signal?.aborted).toBe(true);
    expect(apply).not.toHaveBeenCalled();
  });
});
