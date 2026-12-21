<script setup lang="ts" generic="T extends object">
import { ElButton, ElTable, vLoading } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import EmptyState from '@/components/common/EmptyState.vue';

/**
 * 模型中心的列表：接口返回整份数组、不分页，ElTable 直接全量显示，底部只写「共 N 条」。
 * 首次加载失败时空态显示「加载失败」与重试；empty 插槽放空态里的下一步操作（如「新建」）。
 * 其余属性和事件（row-key、@row-click…）透传给 ElTable。
 */
defineOptions({ name: 'HubTable', inheritAttrs: false });

const props = defineProps<{
  rows: readonly T[];
  loading: boolean;
  failed: boolean;
  /** 如「暂无模型」 */
  emptyText: string;
}>();

const emit = defineEmits<{
  retry: [];
}>();

const slots = defineSlots<{
  /** ElTableColumn 列定义 */
  default?: () => unknown;
  /** 空态里的操作按钮 */
  empty?: () => unknown;
}>();

const { t } = useI18n();
const data = computed(() => [...props.rows]);
</script>

<template>
  <div class="hub-table">
    <ElTable v-loading="loading" :data="data" v-bind="$attrs">
      <slot />
      <template #empty>
        <EmptyState v-if="failed" :text="t('common.loadFailed')">
          <ElButton link type="primary" @click="emit('retry')">{{ t('common.retry') }}</ElButton>
        </EmptyState>
        <EmptyState v-else :text="emptyText">
          <template v-if="slots.empty" #default>
            <slot name="empty" />
          </template>
        </EmptyState>
      </template>
    </ElTable>
    <div v-if="rows.length > 0" class="hub-table__total">
      {{ t('common.total', { n: rows.length }) }}
    </div>
  </div>
</template>

<style scoped lang="scss">
.hub-table {
  &__total {
    padding-top: 12px;
    font-size: 13px;
    color: var(--ap-text-secondary);
    text-align: right;
  }
}
</style>
