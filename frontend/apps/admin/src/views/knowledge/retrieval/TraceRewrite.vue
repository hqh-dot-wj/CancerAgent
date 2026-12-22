<script setup lang="ts">
import { EMPTY_VALUE } from '@agent-platform/shared';
import { ElTag } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { TraceRewriteOut } from '@/api/knowledgeRetrieval';
import StatusTag from '@/components/common/StatusTag.vue';

/**
 * 执行详情里的「改写」：模型、耗时、改写出的子查询；没生效时写降级原因（no_model、timeout、error）。
 * 这次没开改写（rewrite 为空、也没有子查询）时不出现。
 */
const props = defineProps<{
  rewrite: TraceRewriteOut | null;
  queries: readonly string[];
  /** 模型的显示名，由执行详情按模型目录换好 */
  model: string;
}>();

const { t, te } = useI18n();

const shown = computed(() => props.rewrite !== null || props.queries.length > 0);
const degraded = computed(() => props.rewrite?.degraded ?? null);

const reason = computed(() => {
  const code = degraded.value;
  if (!code) {
    return '';
  }
  const key = `kbRetrieval.trace.rewriteDegraded.${code}`;
  return te(key) ? t(key) : code;
});

// 错误码有文案时用文案（如 REWRITE_INVALID_OUTPUT），否则原样显示
const errorText = computed(() => {
  const code = props.rewrite?.error;
  if (!code) {
    return '';
  }
  return te(`errors.${code}`) ? t(`errors.${code}`) : code;
});

const duration = computed(() => {
  const value = props.rewrite?.ms;
  return value === null || value === undefined ? EMPTY_VALUE : t('kbRetrieval.ms', { n: value });
});
</script>

<template>
  <section v-if="shown" class="trace-rewrite">
    <h4 class="trace-rewrite__heading">
      {{ t('kbRetrieval.trace.rewrite') }}
      <template v-if="rewrite">
        <StatusTag v-if="degraded" tone="warning" :label="t('kbRetrieval.trace.degraded')" />
        <StatusTag v-else tone="success" :label="t('kbRetrieval.trace.normal')" />
      </template>
    </h4>
    <dl class="trace-rewrite__facts">
      <div v-if="model" class="trace-rewrite__fact">
        <dt>{{ t('kbRetrieval.trace.model') }}</dt>
        <dd>{{ model }}</dd>
      </div>
      <div v-if="rewrite" class="trace-rewrite__fact">
        <dt>{{ t('kbRetrieval.trace.duration') }}</dt>
        <dd>{{ duration }}</dd>
      </div>
      <div v-if="reason" class="trace-rewrite__fact">
        <dt>{{ t('kbRetrieval.trace.degradedReason') }}</dt>
        <dd>
          <span class="trace-rewrite__warn">
            {{ reason }}<template v-if="errorText"> · {{ errorText }}</template>
          </span>
        </dd>
      </div>
      <div v-if="queries.length > 0" class="trace-rewrite__fact">
        <dt>{{ t('kbRetrieval.trace.rewrittenQueries') }}</dt>
        <dd class="trace-rewrite__queries">
          <ElTag v-for="query in queries" :key="query" size="small">{{ query }}</ElTag>
        </dd>
      </div>
    </dl>
  </section>
</template>

<style scoped lang="scss">
.trace-rewrite {
  &__heading {
    display: flex;
    gap: 8px;
    align-items: center;
    margin: 12px 0 8px;
    font-size: 13px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__facts {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 32px;
    margin: 0 0 12px;
  }

  &__fact {
    display: flex;
    gap: 8px;
    align-items: center;

    dt {
      color: var(--ap-text-secondary);
    }

    dd {
      margin: 0;
      color: var(--ap-text-primary);
    }
  }

  &__queries {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
  }

  &__warn {
    color: var(--el-color-warning);
  }
}
</style>
