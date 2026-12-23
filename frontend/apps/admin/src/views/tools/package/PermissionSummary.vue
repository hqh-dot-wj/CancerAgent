<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { PermissionSummaryOut, RiskLevel } from '@/api/store';
import type { ToolType } from '@/api/toolFunctions';
import RiskTag from './RiskTag.vue';

/**
 * 一个版本的权限摘要（store-v1.md 3.6、12.1）：风险等级、能访问的域名、有副作用的操作（技能是脚本）、
 * 能不能启动子进程、资源上限、要填的密钥、依赖。仓库的包详情、安装和升级对话框、工具的「概览」共用。
 */
defineOptions({ name: 'PermissionSummary' });

const props = defineProps<{
  permissions: PermissionSummaryOut;
  type: ToolType;
  risk: RiskLevel;
}>();

interface NameRow {
  readonly key: string;
  readonly label: string;
  readonly names: readonly string[];
}

const { t } = useI18n();

const sideEffects = computed(() =>
  props.permissions.actions.filter((action) => action.side_effect).map((action) => action.name),
);
const reach = computed<NameRow[]>(() => [
  {
    key: 'network',
    label: t('toolPackage.permissions.network'),
    names: props.permissions.network,
  },
  {
    key: 'actions',
    label: t(`toolPackage.permissions.${props.type === 'skill' ? 'scripts' : 'actions'}`),
    names: sideEffects.value,
  },
]);
const needs = computed<NameRow[]>(() => [
  {
    key: 'secrets',
    label: t('toolPackage.permissions.secrets'),
    names: props.permissions.secrets,
  },
  {
    key: 'runtime',
    label: t('toolPackage.permissions.runtime'),
    names: props.permissions.runtime,
  },
]);
</script>

<template>
  <dl class="permission-summary">
    <dt>{{ t('toolPackage.risk') }}</dt>
    <dd><RiskTag :risk="risk" /></dd>
    <template v-for="row in reach" :key="row.key">
      <dt>{{ row.label }}</dt>
      <dd :data-permission="row.key">
        <code v-for="name in row.names" :key="name" class="permission-summary__name">
          {{ name }}
        </code>
        <template v-if="row.names.length === 0">{{ t('toolPackage.permissions.none') }}</template>
      </dd>
    </template>
    <template v-if="permissions.subprocess">
      <dt>{{ t('toolPackage.permissions.subprocess') }}</dt>
      <dd class="permission-summary__alert" data-permission="subprocess">
        {{ t('toolPackage.permissions.allowed') }}
      </dd>
    </template>
    <dt>{{ t('toolPackage.permissions.timeout') }}</dt>
    <dd data-permission="timeout">
      {{ t('toolPackage.permissions.seconds', { n: permissions.limits.timeout_seconds }) }}
    </dd>
    <dt>{{ t('toolPackage.permissions.memory') }}</dt>
    <dd data-permission="memory">
      {{ t('toolPackage.permissions.megabytes', { n: permissions.limits.memory_mb }) }}
    </dd>
    <template v-for="row in needs" :key="row.key">
      <dt>{{ row.label }}</dt>
      <dd :data-permission="row.key">
        <code v-for="name in row.names" :key="name" class="permission-summary__name">
          {{ name }}
        </code>
        <template v-if="row.names.length === 0">{{ t('toolPackage.permissions.none') }}</template>
      </dd>
    </template>
  </dl>
</template>

<style scoped lang="scss">
.permission-summary {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 10px 20px;
  margin: 0;
  font-size: 14px;
  line-height: 22px;

  dt {
    color: var(--ap-text-secondary);
  }

  dd {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 12px;
    align-items: center;
    min-width: 0;
    margin: 0;
    color: var(--ap-text-primary);
  }

  &__name {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 13px;
    overflow-wrap: anywhere;
  }

  .permission-summary__alert {
    font-weight: 500;
    color: var(--el-color-danger);
  }
}
</style>
