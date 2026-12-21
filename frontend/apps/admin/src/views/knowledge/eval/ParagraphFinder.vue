<script setup lang="ts">
import { ElButton, ElInput, vLoading } from 'element-plus';
import { computed, onMounted, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { hitTest, type HitOut, QUERY_MAX_LENGTH } from '@/api/knowledgeRetrieval';
import { showProblem } from '@/api/problem';
import { useLatestLoad } from '@/composables/useLatestLoad';
import HitResults from '../retrieval/HitResults.vue';

/**
 * 用例弹窗里的「找段落」：用问题（或另填的关键词）跑一次命中测试，从结果里勾选期望段落。
 * 关键词为空时用问题，占位文字就是问题；immediate 时挂载后立即用问题搜一次（编辑用例）。
 */
const props = withDefaults(
  defineProps<{
    kbId: string;
    question: string;
    selected: readonly string[];
    limit: number;
    immediate?: boolean;
  }>(),
  { immediate: false },
);

const emit = defineEmits<{
  toggle: [hit: HitOut, checked: boolean];
  /** 每次搜到结果：弹窗用它给已选段落补上名称 */
  results: [hits: HitOut[]];
}>();

const { t } = useI18n();
const keyword = ref('');
const hits = shallowRef<HitOut[]>();
const load = useLatestLoad({ onError: showProblem });

const query = computed(() => keyword.value.trim() || props.question.trim());
const placeholder = computed(() => props.question.trim() || t('kbRetrieval.cases.keyword'));

function runSearch(): Promise<void> {
  const text = query.value;
  if (!text) {
    return Promise.resolve();
  }
  return load.run(
    (signal) => hitTest(props.kbId, { query: text }, signal),
    (result) => {
      hits.value = result.results;
      emit('results', result.results);
    },
  );
}

onMounted(() => {
  if (props.immediate) {
    void runSearch();
  }
});
</script>

<template>
  <div class="paragraph-finder">
    <div class="paragraph-finder__bar">
      <ElInput
        v-model="keyword"
        name="keyword"
        clearable
        :maxlength="QUERY_MAX_LENGTH"
        :placeholder="placeholder"
        :aria-label="t('kbRetrieval.cases.keyword')"
        @keydown.enter.prevent="runSearch"
      />
      <ElButton :disabled="!query" :loading="load.loading" @click="runSearch">
        {{ t('kbRetrieval.cases.find') }}
      </ElButton>
    </div>
    <div v-if="hits" v-loading="load.loading" class="paragraph-finder__results">
      <HitResults
        :hits="hits"
        selectable
        :selected="selected"
        :limit="limit"
        @toggle="(hit, checked) => emit('toggle', hit, checked)"
      />
    </div>
  </div>
</template>

<style scoped lang="scss">
.paragraph-finder {
  display: flex;
  flex-direction: column;
  gap: 12px;

  &__bar {
    display: flex;
    gap: 12px;
  }

  &__results {
    max-height: 360px;
    overflow-y: auto;
  }
}
</style>
