import { computed, type MaybeRefOrGetter, proxyRefs, ref, toValue } from 'vue';
import { useI18n } from 'vue-i18n';
import { useInterval } from '@/composables/useInterval';

/**
 * 待处理项截止时间的倒计时（admin-agent-v1.md 第 5.7 节），在卡片的 setup 里调用（不要解构）。
 * 每秒走一次，到点以后停；页面隐藏时 useInterval 暂停，回来时立即补一次。
 */

const TICK_MS = 1000;
const SECOND_MS = 1000;
const MINUTE_S = 60;
const HOUR_S = 3600;
const DAY_S = 86_400;

export interface Countdown {
  /** 到点了（截止时间读不出时也算到点，按钮不可点） */
  readonly expired: boolean;
  /** 还剩多久：「9:05」「1:02:03」，一天以上「2 天 3 小时」；到点后为空串 */
  readonly text: string;
}

function pad(value: number): string {
  return String(value).padStart(2, '0');
}

export function useCountdown(deadline: MaybeRefOrGetter<string>): Countdown {
  const { t } = useI18n();
  const now = ref(Date.now());
  const remainingS = computed(() => {
    const at = Date.parse(toValue(deadline));
    return Number.isNaN(at) ? 0 : Math.max(0, Math.ceil((at - now.value) / SECOND_MS));
  });
  const expired = computed(() => remainingS.value === 0);

  const text = computed(() => {
    const total = remainingS.value;
    if (total === 0) {
      return '';
    }
    if (total >= DAY_S) {
      return t('agentRuns.pending.days', {
        d: Math.floor(total / DAY_S),
        h: Math.floor((total % DAY_S) / HOUR_S),
      });
    }
    const hours = Math.floor(total / HOUR_S);
    const minutes = Math.floor((total % HOUR_S) / MINUTE_S);
    const seconds = pad(total % MINUTE_S);
    return hours > 0 ? `${hours}:${pad(minutes)}:${seconds}` : `${minutes}:${seconds}`;
  });

  useInterval(
    () => {
      now.value = Date.now();
    },
    TICK_MS,
    { active: () => !expired.value },
  );

  return proxyRefs({ expired, text });
}
