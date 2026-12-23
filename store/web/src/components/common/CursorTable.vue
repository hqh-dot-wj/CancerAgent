<script setup lang="ts" generic="T extends object">
import { ElButton, ElTable, vLoading } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { problemMessage } from '@/api/problem';
import type { CursorList } from '@/composables/useCursorList';
import EmptyState from './EmptyState.vue';

/**
 * 游标翻页的表格：列写在默认插槽里（ElTableColumn），底部是「共 N 条」和上一页、下一页。
 * 加载失败时空态显示原因和「重试」；已经有数据时，原因显示在分页条上。
 * 其余属性和事件透传给 ElTable。
 */
defineOptions({ name: 'CursorTable', inheritAttrs: false });

const props = defineProps<{
  /** useCursorList 的返回值 */
  list: CursorList<T>;
  /** 如「暂无包」 */
  emptyText: string;
}>();

defineSlots<{
  default?: () => unknown;
  /** 空态里的下一步操作（一个按钮） */
  empty?: () => unknown;
}>();

const { t } = useI18n();
const failure = computed(() => (props.list.error ? problemMessage(props.list.error) : ''));
const showPager = computed(() => props.list.total > 0 || props.list.hasPrev);
const showNav = computed(() => props.list.hasPrev || props.list.hasNext);
</script>

<template>
  <div class="cursor-table">
    <ElTable v-loading="list.loading" :data="list.items" v-bind="$attrs">
      <slot />
      <template #empty>
        <EmptyState v-if="failure" :text="failure">
          <ElButton link type="primary" @click="list.reload()">{{ t('common.retry') }}</ElButton>
        </EmptyState>
        <EmptyState v-else :text="emptyText">
          <template v-if="$slots.empty" #default>
            <slot name="empty" />
          </template>
        </EmptyState>
      </template>
    </ElTable>
    <div v-if="showPager" class="cursor-table__pager">
      <span>{{ t('common.total', { n: list.total }) }}</span>
      <span v-if="failure && list.items.length > 0" class="cursor-table__error" role="alert">
        {{ failure }}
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
  }
}
</style>
