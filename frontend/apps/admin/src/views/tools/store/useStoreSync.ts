import { computed, ref, shallowRef, watch } from 'vue';
import { useInterval } from '@/composables/useInterval';
import { useToolStore } from '@/stores/toolStore';
import { showToolProblem } from '../problems';
import { syncFinished, type SyncWait } from './syncState';

const POLL_MS = 2000;
/** 后台任务没人跑时不一直等下去 */
const MAX_POLLS = 60;

/**
 * 立即同步和它的进度（store-v1.md 6.4、12.1）：接口只投递一次后台任务，之后轮询状态到它跑完，再调 onFinished。
 * 投递成功的响应一律写着正在同步，这时后台任务多半还没开始，所以不算见过它在跑。
 * 打开页面时已经有一次在跑（定时任务、别人点的），也等到它跑完。成功还是失败看状态本身。
 */
export function useStoreSync(onFinished: () => void) {
  const toolStore = useToolStore();
  const wait = shallowRef<SyncWait | null>(null);
  const requesting = ref(false);
  const running = computed(() => requesting.value || wait.value !== null);

  function follow(current: SyncWait): void {
    const { status } = toolStore;
    if (syncFinished(status, current)) {
      wait.value = null;
      onFinished();
    } else if (current.polls >= MAX_POLLS) {
      wait.value = null;
    } else {
      const seen = current.seen || status?.syncing === true;
      wait.value = { ...current, seen, polls: current.polls + 1 };
    }
  }

  async function poll(): Promise<void> {
    await toolStore.refresh();
    if (wait.value !== null) {
      follow(wait.value);
    }
  }

  async function start(): Promise<void> {
    if (running.value) {
      return;
    }
    requesting.value = true;
    try {
      await toolStore.sync();
      wait.value = { before: toolStore.status?.last_attempt_at ?? null, seen: false, polls: 0 };
    } catch (error) {
      showToolProblem(error);
    } finally {
      requesting.value = false;
    }
  }

  watch(
    () => toolStore.status?.syncing === true,
    (syncing) => {
      if (syncing && !running.value) {
        wait.value = { before: null, seen: true, polls: 0 };
      }
    },
    { immediate: true },
  );
  useInterval(poll, POLL_MS, { active: () => wait.value !== null });

  return { running, start };
}
