<script setup lang="ts">
import { ElButton, vLoading } from 'element-plus';
import { shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ReferenceOut, ReferencesOut } from '@/api/modelHub';
import EmptyState from '@/components/common/EmptyState.vue';
import { type LoadTask, useLatestLoad } from '@/composables/useLatestLoad';
import ReferenceList from './ReferenceList.vue';

defineOptions({ name: 'ReferenceSection' });

/**
 * 拉一次引用并列出（引用接口要 model.manage，由调用方先判断）。
 * 只在创建时拉：换成别的对象时由调用方换 key 重建。
 */
const props = defineProps<{
  loader: LoadTask<ReferencesOut>;
}>();

const { t } = useI18n();
const state = useLatestLoad();
const items = shallowRef<ReferenceOut[]>([]);

function reload(): void {
  void state.run(props.loader, (result) => {
    items.value = result.items;
  });
}

reload();
</script>

<template>
  <div v-loading="state.loading" class="reference-section">
    <EmptyState v-if="state.failed" :text="t('common.loadFailed')">
      <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
    </EmptyState>
    <ReferenceList v-else-if="items.length > 0" :items="items" />
    <EmptyState v-else-if="!state.loading" :text="t('models.references.empty')" />
  </div>
</template>

<style scoped lang="scss">
.reference-section {
  min-height: 48px;
}
</style>
