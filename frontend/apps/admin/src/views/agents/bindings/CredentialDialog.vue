<script setup lang="ts">
import { formatDateTime } from '@agent-platform/shared';
import { Plus } from '@element-plus/icons-vue';
import { ElButton, ElDialog, ElTable, ElTableColumn, vLoading } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { deleteHttpCredential, type HttpCredentialOut } from '@/api/toolBindings';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import type { CredentialMode } from './credentialForm';
import CredentialFormDialog from './CredentialFormDialog.vue';
import { useAgentTools } from './useAgentTools';

/**
 * 「管理凭据」（admin-agent-v1.md 第 4.4 节「HTTP 凭据」）：这个智能体的 HTTP 凭据，列名称、类型、目标源、
 * 提示（脱敏）、更新时间。有 edit 时能新建、编辑（名称、目标源）、更换密钥、删除；删除时线上版本还在用
 * 返回 409 CREDENTIAL_IN_USE，按错误码文案提示。列表和 HTTP 请求节点的「认证」下拉共用（useAgentTools）。
 */
defineOptions({ name: 'CredentialDialog' });

const visible = defineModel<boolean>({ required: true });

const { t } = useI18n();
const tools = useAgentTools();
const formOpen = ref(false);
const formMode = ref<CredentialMode>('create');
const editing = ref<HttpCredentialOut | null>(null);

// ElTable 的 data 要可变数组
const credentials = computed<HttpCredentialOut[]>(() => [
  ...(tools?.credentials.items.value ?? []),
]);
const loading = computed(() => tools?.credentials.load.loading ?? false);
const editable = computed(() => tools?.canEdit.value ?? false);

// 每次打开都重拉：别处（另一个标签页、另一个节点）可能改过
watch(
  visible,
  (open) => {
    if (open) {
      void tools?.credentials.reload();
    }
  },
  { immediate: true },
);

/** 列的插槽在收集列时会拿空行调一次，kind 可能没有 */
function kindLabel(kind: HttpCredentialOut['kind'] | undefined): string {
  return kind ? t(`agentTools.credentials.kinds.${kind}`) : '';
}

function openForm(mode: CredentialMode, credential: HttpCredentialOut | null): void {
  formMode.value = mode;
  editing.value = credential;
  formOpen.value = true;
}

async function remove(credential: HttpCredentialOut): Promise<void> {
  if (tools) {
    await deleteHttpCredential(tools.agentId, credential.id);
    tools.credentials.drop(credential.id);
  }
}

function saved(credential: HttpCredentialOut): void {
  tools?.credentials.put(credential);
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('agentTools.credentials.manage')"
    width="800px"
    append-to-body
  >
    <div v-if="editable" class="credential-dialog__toolbar">
      <ElButton type="primary" :icon="Plus" @click="openForm('create', null)">
        {{ t('agentTools.credentials.add') }}
      </ElButton>
    </div>
    <ElTable
      v-loading="loading"
      class="credential-dialog__table"
      :data="credentials"
      row-key="id"
      :empty-text="t('agentTools.credentials.empty')"
    >
      <ElTableColumn prop="name" :label="t('agentTools.credentials.name')" min-width="120" />
      <!-- @vue-generic {HttpCredentialOut} -->
      <ElTableColumn :label="t('agentTools.credentials.kind')" width="130">
        <template #default="{ row }">
          {{ kindLabel(row.kind) }}
        </template>
      </ElTableColumn>
      <ElTableColumn
        prop="allowed_origin"
        :label="t('agentTools.credentials.origin')"
        min-width="180"
        show-overflow-tooltip
      />
      <ElTableColumn
        prop="hint"
        :label="t('agentTools.credentials.hint')"
        min-width="150"
        show-overflow-tooltip
      />
      <!-- @vue-generic {HttpCredentialOut} -->
      <ElTableColumn :label="t('agentTools.credentials.updatedAt')" width="160">
        <template #default="{ row }">
          {{ formatDateTime(row.updated_at) }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {HttpCredentialOut} -->
      <ElTableColumn
        v-if="editable"
        :label="t('agentTools.credentials.actions')"
        width="190"
        fixed="right"
      >
        <template #default="{ row }">
          <ElButton link type="primary" @click="openForm('edit', row)">
            {{ t('agentTools.credentials.edit') }}
          </ElButton>
          <ElButton link type="primary" @click="openForm('rotate', row)">
            {{ t('agentTools.credentials.rotate') }}
          </ElButton>
          <ConfirmAction
            :label="t('agentTools.credentials.remove')"
            :message="t('agentTools.credentials.removeConfirm')"
            type="danger"
            link
            @confirm="remove(row)"
          />
        </template>
      </ElTableColumn>
    </ElTable>
    <CredentialFormDialog
      v-if="tools"
      v-model="formOpen"
      :agent-id="tools.agentId"
      :mode="formMode"
      :credential="editing"
      @saved="saved"
    />
  </ElDialog>
</template>

<style scoped lang="scss">
.credential-dialog {
  &__toolbar {
    display: flex;
    justify-content: flex-end;
    margin-bottom: 12px;
  }
}
</style>
