<script setup lang="ts">
import { ElButton, ElDialog } from 'element-plus';
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { KnowledgeBaseOut } from '@/api/knowledge';
import type { RetrievalOptions } from '@/api/knowledgeRetrieval';
import RetrievalParamsForm from '../retrieval/RetrievalParamsForm.vue';
import { buildOptions, emptyOverrides } from '../retrieval/retrievalOptions';

/**
 * 「带参数运行」：参数表单同命中测试（RetrievalParamsForm），每项为空时用知识库默认值。
 * 提交时 emit run(options)，一项都没改时 options 为 null；成功后由调用方关掉弹窗。
 * 上一次填的参数保留着，方便改一项再跑。
 */
defineProps<{
  kb: KnowledgeBaseOut;
  submitting: boolean;
}>();

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  run: [options: RetrievalOptions | null];
}>();

const { t } = useI18n();
const overrides = ref(emptyOverrides());
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('kbRetrieval.runs.runWithOptions')"
    width="720px"
    append-to-body
    :close-on-click-modal="false"
  >
    <RetrievalParamsForm v-model="overrides" :kb="kb" />
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" @click="emit('run', buildOptions(overrides))">
        {{ t('kbRetrieval.runs.run') }}
      </ElButton>
    </template>
  </ElDialog>
</template>
