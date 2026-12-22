<script setup lang="ts">
import { Setting } from '@element-plus/icons-vue';
import { ElButton, ElOption, ElSelect } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import CredentialDialog from '@/views/agents/bindings/CredentialDialog.vue';
import { useAgentTools } from '@/views/agents/bindings/useAgentTools';
import { configOp } from '../../controls/fieldPath';
import IssueFormItem from '../../controls/IssueFormItem.vue';
import type { GraphOp } from '../../dsl/graph';
import { authOf, credentialIdOf, type HttpAuth, NO_CREDENTIAL } from './httpRequest';

/**
 * HTTP 请求的「认证」（admin-agent-v1.md 第 4.4 节「HTTP 凭据」）：「无」或这个智能体的一个 HTTP 凭据，
 * 下拉的末尾是「管理凭据」（有 edit 时），打开凭据弹窗。凭据列表从页面提供的上下文取（useAgentTools）；
 * 没有时只能选「无」，已选的凭据显示 id。auth 是按 kind 区分的联合，换的时候整个替换。
 * 问题对到 /config/auth/credential_id；localError 是目标检查查出来的（凭据不存在、源对不上）。
 */
defineOptions({ name: 'HttpAuthField' });

const props = withDefaults(
  defineProps<{
    nodeId: string;
    auth?: HttpAuth;
    localError?: string;
  }>(),
  { auth: undefined, localError: '' },
);

const emit = defineEmits<{ apply: [op: GraphOp] }>();

const { t } = useI18n();
const tools = useAgentTools();
tools?.credentials.ensure();
const managing = ref(false);
const select = ref<InstanceType<typeof ElSelect>>();

const selected = computed(() => credentialIdOf(props.auth));
const credentials = computed(() => tools?.credentials.items.value ?? []);
const loading = computed(() => tools?.credentials.load.loading ?? false);
const manageable = computed(() => tools?.canEdit.value ?? false);

function set(value: string): void {
  if (value !== selected.value) {
    emit('apply', configOp(props.nodeId, ['auth'], authOf(value)));
  }
}

function manage(): void {
  select.value?.blur();
  managing.value = true;
}
</script>

<template>
  <IssueFormItem
    :node-id="nodeId"
    path="/config/auth/credential_id"
    :label="t('agentNodes.fields.auth')"
    :local-error="localError"
  >
    <ElSelect
      ref="select"
      :model-value="selected"
      :loading="loading"
      :aria-label="t('agentNodes.fields.auth')"
      @update:model-value="set"
    >
      <ElOption :value="NO_CREDENTIAL" :label="t('agentNodes.http.noAuth')" />
      <ElOption v-for="item in credentials" :key="item.id" :value="item.id" :label="item.name">
        <span class="http-auth__option">
          <span class="http-auth__name">{{ item.name }}</span>
          <span class="http-auth__origin">{{ item.allowed_origin }}</span>
        </span>
      </ElOption>
      <template v-if="manageable" #footer>
        <ElButton :icon="Setting" text size="small" @click="manage">
          {{ t('agentNodes.http.manageCredentials') }}
        </ElButton>
      </template>
    </ElSelect>
  </IssueFormItem>
  <CredentialDialog v-if="tools && manageable" v-model="managing" />
</template>

<style scoped lang="scss">
.http-auth {
  &__option {
    display: flex;
    gap: 12px;
    justify-content: space-between;
  }

  &__name {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  &__origin {
    flex-shrink: 0;
    font-size: 12px;
    color: var(--ap-text-secondary);
  }
}
</style>
