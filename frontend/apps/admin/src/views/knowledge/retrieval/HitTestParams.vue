<script setup lang="ts">
import { ElCollapse, ElCollapseItem } from 'element-plus';
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import RetrievalParamsForm from './RetrievalParamsForm.vue';
import type { RetrievalOverrides } from './retrievalOptions';

/** 命中测试的「参数」折叠面板（默认收起），表单见 RetrievalParamsForm */
defineProps<{
  kb: KnowledgeBaseOut;
}>();

const overrides = defineModel<RetrievalOverrides>({ required: true });

const { t } = useI18n();
const open = ref<string[]>([]);
</script>

<template>
  <ElCollapse v-model="open" class="hit-test-params">
    <ElCollapseItem :title="t('kbRetrieval.params.title')" name="params">
      <RetrievalParamsForm v-model="overrides" :kb="kb" />
    </ElCollapseItem>
  </ElCollapse>
</template>
