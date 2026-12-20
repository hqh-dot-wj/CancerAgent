<script setup lang="ts" generic="T extends object">
import { ElButton, ElTable, type TableInstance, vLoading } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { CursorList } from '@/composables/useCursorList';
import EmptyState from './EmptyState.vue';

/**
 * 游标翻页表格：包一层 ElTable，列用默认插槽写 ElTableColumn；底部分页条显示
 * 「共 N 条」（total_capped 时「共 10000+ 条」）与上一页 / 下一页。
 * 其余属性和事件（row-key、stripe、@row-click、@selection-change…）透传给 ElTable。
 * 加载失败时空态显示「加载失败」与重试；有数据时在分页条提示。
 * @example
 * const list = useCursorList((cursor) => listUsers({ ...filters, cursor }));
 * <CursorTable :list="list" :empty-text="t('iam.users.empty')" row-key="id">
 *   <ElTableColumn prop="username" :label="t('iam.users.username')" />
 * </CursorTable>
 */
defineOptions({ inheritAttrs: false });

const props = withDefaults(
  defineProps<{
    /** useCursorList 的返回值 */
    list: CursorList<T>;
    /** 空态文案，如「暂无用户」；默认「暂无数据」 */
    emptyText?: string;
  }>(),
  { emptyText: '' },
);

defineSlots<{
  /** ElTableColumn 列定义 */
  default?: () => unknown;
  /** 自定义空态（如带「新建」按钮的 EmptyState） */
  empty?: () => unknown;
}>();

const { t } = useI18n();
const tableRef = ref<TableInstance>();

const totalText = computed(() =>
  t(props.list.totalCapped ? 'common.totalCapped' : 'common.total', { n: props.list.total }),
);
const showPager = computed(() => props.list.total > 0 || props.list.hasPrev);
const showNav = computed(() => props.list.hasPrev || props.list.hasNext);
const failedWithRows = computed(() => Boolean(props.list.error) && props.list.items.length > 0);

defineExpose({
  /** 内部的 ElTable 实例（clearSelection、toggleRowSelection 等） */
  table: tableRef,
});
</script>

<template>
  <div class="cursor-table">
    <ElTable ref="tableRef" v-loading="list.loading" :data="list.items" v-bind="$attrs">
      <slot />
      <template #empty>
        <slot name="empty">
          <EmptyState v-if="list.error" :text="t('common.loadFailed')">
            <ElButton link type="primary" @click="list.reload()">{{ t('common.retry') }}</ElButton>
          </EmptyState>
          <EmptyState v-else :text="emptyText || t('common.empty')" />
        </slot>
      </template>
    </ElTable>
    <div v-if="showPager" class="cursor-table__pager">
      <span class="cursor-table__total">{{ totalText }}</span>
      <span v-if="failedWithRows" class="cursor-table__error">
        {{ t('common.loadFailed') }}
        <ElButton link type="primary" @click="list.reload()">{{ t('common.retry') }}</ElButton>
      </span>
      <div v-if="showNav" class="cursor-table__nav">
        <ElButton size="small" :disabled="!list.hasPrev || list.loading" @click="list.prev()">
          {{ t('common.prevPage') }}
        </ElButton>
        <ElButton size="small" :disabled="!list.hasNext || list.loading" @click="list.next()">
          {{ t('common.nextPage') }}
        </ElButton>
      </div>
    </div>
  </div>
</template>

<style scoped lang="scss">
.cursor-table {
  &__pager {
    display: flex;
    gap: 12px;
    align-items: center;
    justify-content: flex-end;
    padding-top: 12px;
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__error {
    display: inline-flex;
    gap: 4px;
    align-items: center;
    color: var(--el-color-danger);
  }

  &__nav {
    display: flex;
    gap: 8px;
  }
}
</style>
