<script setup lang="ts">
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElDrawer, vLoading } from 'element-plus';
import { computed, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { getMigration, type MigrationOut } from '@/api/knowledgeSpaces';
import { showProblem } from '@/api/problem';
import StatusTag from '@/components/common/StatusTag.vue';
import { useModelCatalog } from '@/components/model';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { usePersonName } from '../eval/evalText';
import MigrationEval from './MigrationEval.vue';
import MigrationProgress from './MigrationProgress.vue';
import { MIGRATION_STATUS_TONE, migrationFailureText } from './migrationRules';

/**
 * 一次换模型的详情：打开时用 getMigration 取最新的一份；列表轮询带来的行更新时用较新的那份。
 * 状态、自动切换、发起人与时间、切换人与时间、完成时间、保留期、强制切换理由、失败原因、进度和评测对比。
 */
const props = defineProps<{
  kbId: string;
  /** 列表里的这一行 */
  migration: MigrationOut;
}>();

const visible = defineModel<boolean>({ required: true });

const { t, te } = useI18n();
const catalog = useModelCatalog();
const fetched = shallowRef<MigrationOut>();
const load = useLatestLoad({ onError: showProblem });

const shown = computed<MigrationOut>(() => {
  const own = fetched.value;
  if (!own || own.id !== props.migration.id) {
    return props.migration;
  }
  // 列表这一行更新得更晚（轮询）时用它；时间读不出来时用自己取的
  return Date.parse(props.migration.updated_at) > Date.parse(own.updated_at)
    ? props.migration
    : own;
});
const personName = usePersonName(() => [shown.value.created_by, shown.value.switched_by]);
const title = computed(
  () =>
    `${catalog.spaceLabel(shown.value.from_space_id)} → ${catalog.spaceLabel(shown.value.to_space_id)}`,
);

interface Fact {
  key: string;
  label: string;
  value: string;
}

const facts = computed<Fact[]>(() => {
  const row = shown.value;
  const items: [string, string, string | null | undefined][] = [
    [
      'autoSwitch',
      'kbSpaces.detail.autoSwitch',
      t(row.auto_switch ? 'kbSpaces.detail.yes' : 'kbSpaces.detail.no'),
    ],
    ['createdBy', 'kbSpaces.detail.createdBy', personName(row.created_by)],
    ['createdAt', 'kbSpaces.fields.createdAt', formatDateTime(row.created_at)],
    [
      'switchedBy',
      'kbSpaces.detail.switchedBy',
      row.switched_by ? personName(row.switched_by) : null,
    ],
    [
      'switchedAt',
      'kbSpaces.detail.switchedAt',
      row.switched_at ? formatDateTime(row.switched_at) : null,
    ],
    [
      'finishedAt',
      'kbSpaces.detail.finishedAt',
      row.finished_at ? formatDateTime(row.finished_at) : null,
    ],
    [
      'retireAfter',
      'kbSpaces.detail.retireAfter',
      row.retire_after ? formatDateTime(row.retire_after) : null,
    ],
    ['forceReason', 'kbSpaces.detail.forceReason', row.force_reason],
    [
      'failure',
      'kbSpaces.detail.failure',
      row.error_code ? migrationFailureText(row, { t, te }) : null,
    ],
  ];
  return items.flatMap(([key, label, value]) => (value ? [{ key, label: t(label), value }] : []));
});

watch(
  () => [visible.value, props.migration.id] as const,
  ([open]) => {
    if (open) {
      void load.run(
        (signal) => getMigration(props.kbId, props.migration.id, signal),
        (found) => {
          fetched.value = found;
        },
      );
    }
  },
  { immediate: true },
);
</script>

<template>
  <ElDrawer v-model="visible" size="560px" append-to-body destroy-on-close>
    <template #header="{ titleId }">
      <div class="migration-drawer__head">
        <h2 :id="titleId" class="migration-drawer__title">{{ title }}</h2>
        <StatusTag
          :tone="MIGRATION_STATUS_TONE[shown.status]"
          :label="t(`knowledge.migrationStatus.${shown.status}`)"
        />
      </div>
    </template>
    <div v-loading="load.loading" class="migration-drawer">
      <dl class="migration-drawer__facts">
        <div v-for="fact in facts" :key="fact.key" class="migration-drawer__fact">
          <dt>{{ fact.label }}</dt>
          <dd>{{ fact.value || EMPTY_VALUE }}</dd>
        </div>
      </dl>
      <h3 class="migration-drawer__heading">{{ t('kbSpaces.fields.progress') }}</h3>
      <MigrationProgress :migration="shown" />
      <h3 class="migration-drawer__heading">{{ t('kbSpaces.fields.eval') }}</h3>
      <MigrationEval :migration="shown" />
    </div>
  </ElDrawer>
</template>

<style scoped lang="scss">
.migration-drawer {
  display: flex;
  flex-direction: column;
  gap: 8px;

  &__head {
    display: flex;
    flex: 1;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    min-width: 0;
  }

  &__title {
    margin: 0;
    font-size: 18px;
    font-weight: 600;
    line-height: 1.4;
    color: var(--ap-text-primary);
  }

  &__facts {
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: 8px 24px;
    margin: 0 0 8px;
  }

  &__fact {
    display: contents;

    dt {
      color: var(--ap-text-secondary);
    }

    dd {
      margin: 0;
      color: var(--ap-text-primary);
      overflow-wrap: anywhere;
    }
  }

  &__heading {
    margin: 12px 0 4px;
    font-size: 14px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }
}
</style>
