<script setup lang="ts">
import { saveBlob } from '@agent-platform/api-client';
import { Can } from '@agent-platform/auth';
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import {
  ElButton,
  ElDatePicker,
  ElInput,
  ElOption,
  ElOptionGroup,
  ElSelect,
  ElTableColumn,
} from 'element-plus';
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type AuditLogOut, exportAuditLogs, listAuditLogs } from '@/api/audit';
import { showProblem } from '@/api/problem';
import CursorTable from '@/components/common/CursorTable.vue';
import FilterBar from '@/components/common/FilterBar.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useCursorList } from '@/composables/useCursorList';
import { useDebounced } from '@/composables/useDebounced';
import AuditLogDetail from './AuditLogDetail.vue';
import { AUDIT_CATEGORIES, AUDIT_RESOURCE_TYPES } from './catalog';
import {
  actionFits,
  actionGroups,
  actionLabel,
  actorLabel,
  AUDIT_OUTCOMES,
  type AuditFilterValues,
  type AuditFixedFilters,
  buildAuditFilters,
  categoryLabel,
  OUTCOME_TONES,
  outcomeLabel,
  RANGE_DEFAULT_TIME,
  resourceParts,
  resourceTypeLabel,
} from './format';

/**
 * 审计日志表格（筛选、导出、展开看详情）。嵌到资源详情页的「审计」页签时传 fixed：
 * 固定的条件不显示控件，但每次查询和导出都会带上。
 * @example <AuditList :fixed="{ resource_type: 'knowledge_base', resource_id: kb.id }" />
 */
defineOptions({ name: 'AuditList' });

const props = withDefaults(
  defineProps<{
    fixed?: AuditFixedFilters;
  }>(),
  { fixed: () => ({}) },
);

/** 响应没给文件名时的兜底 */
const EXPORT_FALLBACK_NAME = 'audit-logs.csv';

const { t, te } = useI18n();
const i18n = { t: (key: string) => t(key), te: (key: string) => te(key) };

const values = reactive<AuditFilterValues>({
  actor: '',
  category: undefined,
  action: undefined,
  outcome: undefined,
  resource_type: undefined,
  range: null,
});
const actorInput = ref('');
// 操作人输入停顿后再筛选，停顿时长与其他列表的关键词筛选相同（INPUT_DEBOUNCE_MS）
const actor = useDebounced((value: string) => {
  values.actor = value;
});
const actionKeyword = ref('');
const exporting = ref(false);

const filters = computed(() => buildAuditFilters(values, props.fixed));
const groups = computed(() => actionGroups(values.category, actionKeyword.value, i18n));

const list = useCursorList((cursor) => listAuditLogs({ ...filters.value, cursor }));

// 比较序列化后的条件：父组件每次渲染都传一个新的 fixed 对象时不会重复请求
watch(
  () => JSON.stringify(filters.value),
  () => void list.reset(),
);

watch(
  () => values.category,
  (category) => {
    if (values.action && !actionFits(values.action, category)) {
      values.action = undefined;
    }
  },
);

function filterActions(keyword: string): void {
  actionKeyword.value = keyword;
}

function rowKey(log: AuditLogOut): string {
  return log.id;
}

async function exportLogs(): Promise<void> {
  exporting.value = true;
  try {
    const file = await exportAuditLogs(filters.value);
    saveBlob(file.blob, file.filename ?? EXPORT_FALLBACK_NAME);
  } catch (error) {
    showProblem(error);
  } finally {
    exporting.value = false;
  }
}
</script>

<template>
  <div class="audit-list">
    <FilterBar>
      <ElInput
        v-if="!fixed.actor"
        v-model="actorInput"
        :placeholder="t('audit.filters.actor')"
        :aria-label="t('audit.filters.actor')"
        clearable
        @input="actor.schedule"
        @keyup.enter="actor.flush(actorInput)"
        @clear="actor.flush('')"
      />
      <ElSelect
        v-model="values.category"
        :placeholder="t('audit.filters.category')"
        :aria-label="t('audit.filters.category')"
        clearable
      >
        <ElOption
          v-for="category in AUDIT_CATEGORIES"
          :key="category"
          :value="category"
          :label="categoryLabel(category, i18n)"
        />
      </ElSelect>
      <ElSelect
        v-model="values.action"
        :placeholder="t('audit.filters.action')"
        :aria-label="t('audit.filters.action')"
        filterable
        clearable
        :filter-method="filterActions"
      >
        <ElOptionGroup v-for="group in groups" :key="group.category" :label="group.label">
          <ElOption
            v-for="option in group.actions"
            :key="option.value"
            :value="option.value"
            :label="option.label"
          />
        </ElOptionGroup>
      </ElSelect>
      <ElSelect
        v-model="values.outcome"
        :placeholder="t('audit.filters.outcome')"
        :aria-label="t('audit.filters.outcome')"
        clearable
      >
        <ElOption
          v-for="outcome in AUDIT_OUTCOMES"
          :key="outcome"
          :value="outcome"
          :label="outcomeLabel(outcome, i18n)"
        />
      </ElSelect>
      <ElSelect
        v-if="!fixed.resource_type"
        v-model="values.resource_type"
        :placeholder="t('audit.filters.resourceType')"
        :aria-label="t('audit.filters.resourceType')"
        filterable
        clearable
      >
        <ElOption
          v-for="type in AUDIT_RESOURCE_TYPES"
          :key="type"
          :value="type"
          :label="resourceTypeLabel(type, i18n)"
        />
      </ElSelect>
      <ElDatePicker
        v-model="values.range"
        type="datetimerange"
        :start-placeholder="t('audit.filters.start')"
        :end-placeholder="t('audit.filters.end')"
        :default-time="RANGE_DEFAULT_TIME"
      />
      <template #actions>
        <Can perm="audit.log.export">
          <ElButton :loading="exporting" @click="exportLogs">{{ t('audit.export') }}</ElButton>
        </Can>
      </template>
    </FilterBar>

    <CursorTable :list="list" :empty-text="t('audit.empty')" :row-key="rowKey">
      <!-- @vue-generic {AuditLogOut} -->
      <ElTableColumn type="expand">
        <template #default="{ row }">
          <AuditLogDetail :log="row" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {AuditLogOut} -->
      <ElTableColumn :label="t('audit.columns.at')" width="172">
        <template #default="{ row }">{{ formatDateTime(row.at) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {AuditLogOut} -->
      <ElTableColumn :label="t('audit.columns.actor')" min-width="120" show-overflow-tooltip>
        <template #default="{ row }">{{ actorLabel(row, i18n) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {AuditLogOut} -->
      <ElTableColumn :label="t('audit.columns.action')" min-width="140">
        <template #default="{ row }">
          <span :title="row.action">{{ actionLabel(row.action, i18n) }}</span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {AuditLogOut} -->
      <ElTableColumn :label="t('audit.columns.resource')" min-width="200" show-overflow-tooltip>
        <template #default="{ row }">
          <span v-if="resourceParts(row, i18n).type" class="audit-list__resource-type">
            {{ resourceParts(row, i18n).type }}
          </span>
          {{ resourceParts(row, i18n).name }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {AuditLogOut} -->
      <ElTableColumn :label="t('audit.columns.outcome')" width="96">
        <template #default="{ row }">
          <StatusTag :tone="OUTCOME_TONES[row.outcome]" :label="outcomeLabel(row.outcome, i18n)" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {AuditLogOut} -->
      <ElTableColumn :label="t('audit.columns.ip')" min-width="130">
        <template #default="{ row }">{{ row.ip || EMPTY_VALUE }}</template>
      </ElTableColumn>
    </CursorTable>
  </div>
</template>

<style scoped lang="scss">
.audit-list {
  &__resource-type {
    margin-right: 6px;
    color: var(--ap-text-secondary);
  }
}
</style>
