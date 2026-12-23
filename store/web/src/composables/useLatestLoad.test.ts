import { describe, expect, it } from 'vitest';
import { effectScope } from 'vue';
import { useLatestLoad } from './useLatestLoad';

/** 能在外面决定什么时候回来的请求 */
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((onResolve, onReject) => {
    resolve = onResolve;
    reject = onReject;
  });
  return { promise, resolve, reject };
}

describe('useLatestLoad', () => {
  it('先发的后回来，结果丢掉：显示的总是最后要的那个', async () => {
    const load = useLatestLoad();
    const applied: string[] = [];
    const first = deferred<string>();
    const second = deferred<string>();
    const runs = [
      load.run(
        () => first.promise,
        (value) => applied.push(value),
      ),
      load.run(
        () => second.promise,
        (value) => applied.push(value),
      ),
    ];
    second.resolve('第二个');
    await runs[1];
    expect(load.loading).toBe(false);
    first.resolve('第一个');
    await runs[0];
    expect(applied).toEqual(['第二个']);
  });

  it('先发的后失败，不盖掉已经显示的', async () => {
    const load = useLatestLoad();
    const first = deferred<string>();
    const run = load.run(
      () => first.promise,
      () => undefined,
    );
    await load.run(
      () => Promise.resolve('ok'),
      () => undefined,
    );
    first.reject(new Error('test'));
    await run;
    expect(load.error).toBeUndefined();
  });

  it('失败时记下错误，重新加载时清掉', async () => {
    const load = useLatestLoad();
    const failure = new Error('test');
    await load.run(
      () => Promise.reject(failure),
      () => undefined,
    );
    expect(load.error).toBe(failure);
    const again = deferred<string>();
    const run = load.run(
      () => again.promise,
      () => undefined,
    );
    expect(load).toMatchObject({ loading: true, error: undefined });
    again.resolve('ok');
    await run;
    expect(load.loading).toBe(false);
  });

  it('静默刷新：不显示加载状态，失败也不记；正在加载时跳过', async () => {
    const load = useLatestLoad();
    const quiet = deferred<string>();
    const run = load.run(
      () => quiet.promise,
      () => undefined,
      true,
    );
    expect(load.loading).toBe(false);
    quiet.reject(new Error('test'));
    await run;
    expect(load.error).toBeUndefined();

    const slow = deferred<string>();
    const applied: string[] = [];
    const loading = load.run(
      () => slow.promise,
      (value) => applied.push(value),
    );
    await load.run(
      () => Promise.resolve('静默的'),
      (value) => applied.push(value),
      true,
    );
    slow.resolve('正在加载的');
    await loading;
    expect(applied).toEqual(['正在加载的']);
  });

  it('离开页面以后回来的丢掉', async () => {
    const scope = effectScope();
    const load = scope.run(() => useLatestLoad())!;
    const applied: string[] = [];
    const late = deferred<string>();
    const run = load.run(
      () => late.promise,
      (value) => applied.push(value),
    );
    scope.stop();
    late.resolve('晚了');
    await run;
    expect(applied).toEqual([]);
  });
});
