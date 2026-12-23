<script setup lang="ts">
import { ElDescriptions, ElDescriptionsItem } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import StatusTag from '@/components/common/StatusTag.vue';
import RiskTag from '@/components/package/RiskTag.vue';
import { EMPTY_VALUE } from '@/utils/format';
import { revealInvisible } from '@/utils/invisible';
import { readPermissions } from './permissions';

/** 权限摘要：平台的管理员安装时要确认的内容（docs/design/store-v1.md 3.6） */
const props = defineProps<{
  permissions: Readonly<Record<string, unknown>>;
}>();

const { t } = useI18n();
const summary = computed(() => readPermissions(props.permissions));
const lists = computed(() => [
  { label: t('permissions.kind.network'), items: summary.value.network },
  { label: t('permissions.kind.secret'), items: summary.value.secrets },
  { label: t('permissions.kind.runtime'), items: summary.value.runtime },
]);
const limits = computed(() => {
  const { timeoutSeconds, memoryMb } = summary.value;
  return [
    { label: t('permissions.kind.timeout'), key: 'permissions.seconds', n: timeoutSeconds },
    { label: t('permissions.kind.memory'), key: 'permissions.megabytes', n: memoryMb },
  ];
});
</script>

<template>
  <ElDescriptions :column="2" border label-width="120px">
    <ElDescriptionsItem :label="t('permissions.kind.risk')">
      <RiskTag :risk="summary.risk" />
    </ElDescriptionsItem>
    <ElDescriptionsItem :label="t('permissions.kind.subprocess')">
      <StatusTag
        :tone="summary.subprocess ? 'danger' : 'info'"
        :label="t(summary.subprocess ? 'permissions.allowed' : 'permissions.denied')"
      />
    </ElDescriptionsItem>
    <ElDescriptionsItem v-for="limit in limits" :key="limit.label" :label="limit.label">
      {{ limit.n === null ? EMPTY_VALUE : t(limit.key, { n: limit.n }) }}
    </ElDescriptionsItem>
    <ElDescriptionsItem :label="t('permissions.kind.action')" :span="2">
      <ul v-if="summary.actions.length > 0" class="permission-summary__list">
        <li v-for="action in summary.actions" :key="action.name">
          <span class="mono">{{ revealInvisible(action.name) }}</span>
          <StatusTag v-if="action.sideEffect" tone="warning" :label="t('permissions.sideEffect')" />
        </li>
      </ul>
      <template v-else>{{ EMPTY_VALUE }}</template>
    </ElDescriptionsItem>
    <ElDescriptionsItem v-for="list in lists" :key="list.label" :label="list.label" :span="2">
      <ul v-if="list.items.length > 0" class="permission-summary__list">
        <li v-for="item in list.items" :key="item" class="mono">{{ revealInvisible(item) }}</li>
      </ul>
      <template v-else>{{ EMPTY_VALUE }}</template>
    </ElDescriptionsItem>
  </ElDescriptions>
</template>

<style scoped lang="scss">
.permission-summary__list {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 20px;
  padding: 0;
  margin: 0;
  list-style: none;

  li {
    display: inline-flex;
    gap: 6px;
    align-items: center;
    min-width: 0;
  }
}
</style>
