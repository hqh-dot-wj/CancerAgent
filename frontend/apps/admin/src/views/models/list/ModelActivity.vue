<script setup lang="ts">
import { ElDescriptions, ElDescriptionsItem } from 'element-plus';
import { useI18n } from 'vue-i18n';
import type { ConnectivityTestOut } from '@/api/modelHub';
import StatusTag from '@/components/common/StatusTag.vue';
import { callsText, costText, type ModelUsage7d, WINDOW_DAYS } from './useModelUsage7d';

defineOptions({ name: 'ModelActivity' });

/** 模型详情顶部的读数：近 7 天调用、费用，以及本页会话里最近一次测试连通的结果 */
defineProps<{
  usage?: ModelUsage7d;
  lastTest?: ConnectivityTestOut;
}>();

const COLUMNS = 3;

const { t } = useI18n();
</script>

<template>
  <ElDescriptions class="model-activity" :column="COLUMNS" border>
    <ElDescriptionsItem :label="t('models.list.columns.calls7d', { days: WINDOW_DAYS })">
      <span class="model-activity__calls">{{ callsText(usage) }}</span>
    </ElDescriptionsItem>
    <ElDescriptionsItem :label="t('models.list.columns.cost7d', { days: WINDOW_DAYS })">
      <span class="model-activity__cost">{{ costText(usage) }}</span>
    </ElDescriptionsItem>
    <ElDescriptionsItem v-if="lastTest" :label="t('models.list.drawer.lastTest')">
      <span class="model-activity__test">
        <StatusTag
          :tone="lastTest.ok ? 'success' : 'danger'"
          :label="t(lastTest.ok ? 'models.list.drawer.testOk' : 'models.list.drawer.testFailed')"
        />
        <span class="model-activity__detail">
          {{
            lastTest.ok
              ? t('models.latency', { ms: Math.round(lastTest.latency_ms) })
              : lastTest.detail
          }}
        </span>
      </span>
    </ElDescriptionsItem>
  </ElDescriptions>
</template>

<style scoped lang="scss">
.model-activity {
  &__test {
    display: inline-flex;
    gap: 6px;
    align-items: center;
  }

  &__detail {
    word-break: break-all;
  }
}
</style>
