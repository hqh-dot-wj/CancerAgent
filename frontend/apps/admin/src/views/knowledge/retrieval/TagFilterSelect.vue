<script setup lang="ts">
import { ElOption, ElSelect } from 'element-plus';
import { shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { listDocumentTags, type TagCountOut } from '@/api/knowledge';
import { showProblem } from '@/api/problem';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { RETRIEVAL_TAGS_MAX } from './retrievalOptions';

/**
 * 标签过滤：从知识库的文档标签（/document-tags，按文档数倒序）里多选，不能新建。
 * 第一次展开下拉时才取标签，取失败下次展开再取。
 */
const props = defineProps<{
  kbId: string;
}>();

const tags = defineModel<string[]>({ required: true });

const { t } = useI18n();
const options = shallowRef<TagCountOut[]>([]);
const loaded = shallowRef(false);
const load = useLatestLoad({ onError: showProblem });

function onVisible(open: boolean): void {
  if (!open || loaded.value || load.loading) {
    return;
  }
  void load.run(
    (signal) => listDocumentTags(props.kbId, signal),
    (items) => {
      options.value = items;
      loaded.value = true;
    },
  );
}
</script>

<template>
  <ElSelect
    v-model="tags"
    class="tag-filter-select"
    multiple
    filterable
    collapse-tags
    collapse-tags-tooltip
    name="tags"
    :multiple-limit="RETRIEVAL_TAGS_MAX"
    :loading="load.loading"
    :placeholder="t('kbRetrieval.params.tags')"
    :aria-label="t('kbRetrieval.params.tags')"
    :no-data-text="t('kbRetrieval.params.noTags')"
    @visible-change="onVisible"
  >
    <ElOption v-for="item in options" :key="item.tag" :value="item.tag" :label="item.tag">
      <span class="tag-filter-select__option">
        <span>{{ item.tag }}</span>
        <span class="tag-filter-select__count">{{ item.count }}</span>
      </span>
    </ElOption>
  </ElSelect>
</template>

<style scoped lang="scss">
.tag-filter-select {
  &__option {
    display: flex;
    gap: 12px;
    justify-content: space-between;
  }

  &__count {
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-secondary);
  }
}
</style>
