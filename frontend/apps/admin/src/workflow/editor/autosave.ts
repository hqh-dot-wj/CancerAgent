/**
 * 自动保存的节奏（admin-agent-v1.md 第 0、3.2 节）：最后一次修改后 1.5 秒保存；
 * 一直在改时，从第一次没保存的修改起最长 10 秒一定保存一次。到点时调 run，由草稿编辑器去存。
 */

/** 最后一次修改后多久保存 */
export const SAVE_DELAY_MS = 1500;
/** 连续修改时最长多久保存一次 */
export const SAVE_MAX_WAIT_MS = 10_000;

export interface SaveScheduler {
  /** 有了新的修改：重新计停顿；还没在计最长等待时开始计 */
  touch(): void;
  /** 取消还没到点的保存（马上要存、或丢掉本地修改时） */
  cancel(): void;
}

export function createSaveScheduler(
  run: () => void,
  delay: number = SAVE_DELAY_MS,
  maxWait: number = SAVE_MAX_WAIT_MS,
): SaveScheduler {
  let idle: ReturnType<typeof setTimeout> | undefined;
  let deadline: ReturnType<typeof setTimeout> | undefined;

  function cancel(): void {
    clearTimeout(idle);
    clearTimeout(deadline);
    idle = undefined;
    deadline = undefined;
  }

  function fire(): void {
    cancel();
    run();
  }

  function touch(): void {
    clearTimeout(idle);
    idle = setTimeout(fire, delay);
    deadline ??= setTimeout(fire, maxWait);
  }

  return { touch, cancel };
}
