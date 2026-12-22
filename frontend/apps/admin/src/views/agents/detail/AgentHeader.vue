<script setup lang="ts">
import { ElButton, ElMessage } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { type AgentOut, deleteAgent } from '@/api/agents';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { agentAllows } from '../tabs';
import PublishDialog from '../versions/PublishDialog.vue';
import AgentReadouts from './AgentReadouts.vue';

/**
 * 详情页头：标题是智能体名称，右侧「发布」「删除」；下一行是读数（AgentReadouts）。
 * - 发布要 publish，而且要有 view：发布弹窗从编辑器取草稿，只有 manage_any 的人没有编辑器；
 * - 删除要 delete，后果写在确认框里。
 * 发布成功、删除成功交给父组件（重新拉智能体、回列表）。
 */
defineOptions({ name: 'AgentHeader' });

const props = defineProps<{
  agent: AgentOut;
  /** 读数末尾的「有未发布的修改」 */
  unpublished: boolean;
}>();

const emit = defineEmits<{
  published: [];
  deleted: [];
}>();

const { t } = useI18n();
const publishing = ref(false);

const publishable = computed(
  () => agentAllows(props.agent, 'publish') && agentAllows(props.agent, 'view'),
);
const deletable = computed(() => agentAllows(props.agent, 'delete'));

async function remove(): Promise<void> {
  await deleteAgent(props.agent.id);
  ElMessage.success(t('agents.deleted'));
  emit('deleted');
}
</script>

<template>
  <PageHeader :title="agent.name">
    <template v-if="publishable || deletable" #actions>
      <ElButton v-if="publishable" type="primary" @click="publishing = true">
        {{ t('agents.publish') }}
      </ElButton>
      <ConfirmAction
        v-if="deletable"
        :label="t('agents.delete')"
        :message="t('agents.deleteConfirm')"
        type="danger"
        @confirm="remove"
      />
    </template>
  </PageHeader>
  <AgentReadouts :agent="agent" :unpublished="unpublished" />
  <PublishDialog
    v-if="publishable"
    v-model="publishing"
    :agent="agent"
    @published="emit('published')"
  />
</template>
