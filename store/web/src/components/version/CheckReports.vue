<script setup lang="ts">
import { ElButton, ElTable, ElTableColumn } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { CheckReport, Finding } from '@/api/types';
import EmptyState from '@/components/common/EmptyState.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { formatTime } from '@/utils/format';
import { revealInvisible } from '@/utils/invisible';
import { findingFile, LEVEL_TONES, RESULT_TONES, sortFindings } from './findings';

/** 自动检查的报告，一个检查器一组；点位置跳到文件里那一行（docs/design/store-v1.md 4.6） */
const props = defineProps<{
  checks: readonly CheckReport[];
  /** 能不能打开包里的文件；不能时位置只是文字 */
  openable: boolean;
}>();

const emit = defineEmits<{
  locate: [path: string, line: number];
}>();

const { t, te } = useI18n();
const groups = computed(() =>
  props.checks.map((report) => ({ ...report, findings: sortFindings(report.findings) })),
);

/** 检查器由后端增减，没有对应文案的显示它自己的名字 */
function checkerName(checker: string): string {
  const key = `checks.checker.${checker}`;
  return te(key) ? t(key) : checker;
}

function location(finding: Finding): string {
  const file = revealInvisible(finding.file ?? '');
  return finding.line ? `${file}:${finding.line}` : file;
}
</script>

<template>
  <div v-if="groups.length > 0" class="check-reports">
    <section v-for="group in groups" :key="group.checker" class="check-reports__group">
      <header class="check-reports__head">
        <h2 class="check-reports__name">{{ checkerName(group.checker) }}</h2>
        <StatusTag :tone="RESULT_TONES[group.result]" :label="t(`checks.result.${group.result}`)" />
        <span class="check-reports__meta">
          {{ t('checks.version', { version: group.checker_version }) }}
        </span>
        <span class="check-reports__meta">{{ formatTime(group.finished_at) }}</span>
      </header>
      <ElTable v-if="group.findings.length > 0" :data="group.findings">
        <!-- @vue-generic {Finding} -->
        <ElTableColumn :label="t('checks.columns.level')" width="80">
          <template #default="{ row }">
            <StatusTag
              v-if="row.level"
              :tone="LEVEL_TONES[row.level]"
              :label="t(`checks.level.${row.level}`)"
            />
          </template>
        </ElTableColumn>
        <!-- @vue-generic {Finding} -->
        <ElTableColumn :label="t('checks.columns.message')" min-width="320">
          <template #default="{ row }">
            <div class="check-reports__message">{{ revealInvisible(row.message ?? '') }}</div>
            <div class="check-reports__meta mono">{{ row.rule }}</div>
          </template>
        </ElTableColumn>
        <!-- @vue-generic {Finding} -->
        <ElTableColumn :label="t('checks.columns.location')" min-width="220">
          <template #default="{ row }">
            <ElButton
              v-if="row.file && openable"
              class="check-reports__location mono"
              link
              type="primary"
              @click="emit('locate', findingFile(row), row.line ?? 0)"
            >
              {{ location(row) }}
            </ElButton>
            <span v-else class="mono">{{ location(row) }}</span>
          </template>
        </ElTableColumn>
      </ElTable>
    </section>
  </div>
  <EmptyState v-else :text="t('checks.empty')" />
</template>

<style scoped lang="scss">
.check-reports {
  display: flex;
  flex-direction: column;
  gap: 20px;

  &__head {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 12px;
    align-items: center;
    margin-bottom: 8px;
  }

  &__name {
    margin: 0;
    font-size: 15px;
    font-weight: 600;
    line-height: 1.5;
  }

  &__meta {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__message {
    overflow-wrap: anywhere;
    white-space: pre-wrap;
  }

  // 路径可能很长：按钮默认不换行，这里放开
  &__location {
    height: auto;
    padding: 0;
    line-height: 1.5;
    text-align: left;
    white-space: normal;
  }
}
</style>
